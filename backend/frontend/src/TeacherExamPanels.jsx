import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import FormattedTextarea from "./components/FormattedTextarea";
import RichText from "./components/RichText";
import { formatDate, MetricCard, MultiSelectBox, requestJson, Spinner, MeetingLinkField, MEET_LINK_PATTERN } from "./AppShared";
import { CalendarClock, ClipboardList, Clock3, FileCheck, Hourglass, Megaphone, Pencil, Plus, RefreshCw, Search, Send, Video } from "lucide-react";
import { EmptyState, MetricTile, Skeleton, clockTime, dateTile, relativeDay, stagger, toneIndex } from "./teacher/TeacherKit";
import { setLastActiveExamId, clearLastActiveExamId } from "./examBuilderDraft";

const IMPORT_SAMPLE = `1. What is the capital of France?
A. Paris
B. Lagos
C. Rome
D. Madrid
Answer: A`;

const TEXT_IMPORT_EXTENSIONS = new Set(["csv", "tsv", "txt", "tdx", "json", "qti", "xml"]);
const WORD_IMPORT_EXTENSIONS = new Set(["docx"]);

const bytesStartWithZipHeader = (bytes) => bytes?.[0] === 0x50 && bytes?.[1] === 0x4b;

const bytesStartWithPdfHeader = (bytes) =>
  bytes?.[0] === 0x25 && bytes?.[1] === 0x50 && bytes?.[2] === 0x44 && bytes?.[3] === 0x46;

let pdfjsLibPromise = null;
const loadPdfJs = () => {
  if (!pdfjsLibPromise) {
    pdfjsLibPromise = Promise.all([
      import("pdfjs-dist"),
      import("pdfjs-dist/build/pdf.worker.min.mjs?url"),
    ]).then(([pdfjsLib, workerModule]) => {
      pdfjsLib.GlobalWorkerOptions.workerSrc = workerModule.default;
      return pdfjsLib;
    });
  }
  return pdfjsLibPromise;
};

const extractPdfText = async (arrayBuffer) => {
  let pdfjsLib;
  try {
    pdfjsLib = await loadPdfJs();
  } catch {
    throw new Error("Could not load the PDF reader. Check your connection and try again.");
  }

  let pdf;
  try {
    pdf = await pdfjsLib.getDocument({ data: arrayBuffer }).promise;
  } catch {
    throw new Error("This PDF could not be read. It may be corrupted or password-protected.");
  }

  const pageTexts = [];
  for (let pageNumber = 1; pageNumber <= pdf.numPages; pageNumber += 1) {
    const page = await pdf.getPage(pageNumber);
    const content = await page.getTextContent();
    let pageText = "";
    content.items.forEach((item) => {
      if (typeof item.str !== "string") return;
      pageText += item.str;
      pageText += item.hasEOL ? "\n" : " ";
    });
    pageTexts.push(pageText.replace(/[ \t]+\n/g, "\n").trim());
  }

  const text = pageTexts.join("\n\n").replace(/\n{3,}/g, "\n\n").trim();
  if (!text) {
    throw new Error("This PDF has no extractable text (it may be a scanned image). Convert it to DOCX, TXT, or CSV and try again.");
  }
  return text;
};

const decodeTextBytes = (bytes) => new TextDecoder("utf-8").decode(bytes);

const looksReadableText = (text) => {
  const value = String(text || "").replace(/\s/g, "");
  if (!value) return false;
  const sample = value.slice(0, 4000);
  const replacementCount = (sample.match(/\uFFFD/g) || []).length;
  const controlCount = (sample.match(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g) || []).length;
  return (replacementCount + controlCount) / sample.length < 0.08;
};

const decodeReadableText = (bytes) => {
  const text = decodeTextBytes(bytes).replace(/\u0000/g, "");
  return looksReadableText(text) ? text : "";
};

const inflateBytes = async (bytes, format) => {
  if (typeof DecompressionStream === "undefined") {
    throw new Error("Compressed TDX files are not supported in this browser.");
  }
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream(format));
  return new Uint8Array(await new Response(stream).arrayBuffer());
};

const tryDecompressText = async (bytes) => {
  const candidates = [bytes];
  if (bytes.length > 2) {
    candidates.push(bytes.slice(2));
  }
  for (const candidate of candidates) {
    for (const format of ["gzip", "deflate", "deflate-raw"]) {
      try {
        const inflated = await inflateBytes(candidate, format);
        const text = decodeReadableText(inflated);
        if (text) return text;
      } catch {
        // Try the next container/compression shape.
      }
    }
  }
  return "";
};

const getFileExtension = (fileName = "") => {
  const match = String(fileName).toLowerCase().match(/\.([a-z0-9]+)$/);
  return match ? match[1] : "";
};

const readZipEntryBytes = async (arrayBuffer, targetName) => {
  const view = new DataView(arrayBuffer);
  const bytes = new Uint8Array(arrayBuffer);
  let eocdOffset = -1;
  for (let offset = bytes.length - 22; offset >= 0; offset -= 1) {
    if (view.getUint32(offset, true) === 0x06054b50) {
      eocdOffset = offset;
      break;
    }
  }
  if (eocdOffset < 0) {
    throw new Error("This DOCX file could not be read.");
  }

  const entryCount = view.getUint16(eocdOffset + 10, true);
  const centralDirectoryOffset = view.getUint32(eocdOffset + 16, true);
  let offset = centralDirectoryOffset;

  for (let index = 0; index < entryCount; index += 1) {
    if (view.getUint32(offset, true) !== 0x02014b50) {
      break;
    }
    const compressionMethod = view.getUint16(offset + 10, true);
    const compressedSize = view.getUint32(offset + 20, true);
    const fileNameLength = view.getUint16(offset + 28, true);
    const extraLength = view.getUint16(offset + 30, true);
    const commentLength = view.getUint16(offset + 32, true);
    const localHeaderOffset = view.getUint32(offset + 42, true);
    const fileName = decodeTextBytes(bytes.slice(offset + 46, offset + 46 + fileNameLength));

    if (fileName === targetName) {
      if (view.getUint32(localHeaderOffset, true) !== 0x04034b50) {
        throw new Error("This DOCX file has an invalid document entry.");
      }
      const localNameLength = view.getUint16(localHeaderOffset + 26, true);
      const localExtraLength = view.getUint16(localHeaderOffset + 28, true);
      const dataStart = localHeaderOffset + 30 + localNameLength + localExtraLength;
      const compressedBytes = bytes.slice(dataStart, dataStart + compressedSize);
      if (compressionMethod === 0) {
        return compressedBytes;
      }
      if (compressionMethod !== 8 || typeof DecompressionStream === "undefined") {
        throw new Error("This DOCX compression format is not supported in this browser.");
      }
      const stream = new Blob([compressedBytes]).stream().pipeThrough(new DecompressionStream("deflate-raw"));
      return new Uint8Array(await new Response(stream).arrayBuffer());
    }

    offset += 46 + fileNameLength + extraLength + commentLength;
  }

  throw new Error("This DOCX file does not contain a readable Word document.");
};

const docxXmlToText = (xmlText) => {
  const documentXml = new DOMParser().parseFromString(xmlText, "application/xml");
  if (documentXml.getElementsByTagName("parsererror").length) {
    throw new Error("The DOCX document XML could not be parsed.");
  }
  const paragraphs = Array.from(documentXml.getElementsByTagNameNS("*", "p"));
  return paragraphs
    .map((paragraph) => {
      const chunks = [];
      Array.from(paragraph.getElementsByTagNameNS("*", "r")).forEach((run) => {
        const verticalAlign = run.getElementsByTagNameNS("*", "vertAlign")[0]?.getAttribute("w:val")
          || run.getElementsByTagNameNS("*", "vertAlign")[0]?.getAttribute("val")
          || "";
        const text = Array.from(run.getElementsByTagNameNS("*", "t")).map((node) => node.textContent || "").join("");
        if (text) {
          if (verticalAlign === "superscript") {
            chunks.push(`<sup>${text}</sup>`);
          } else if (verticalAlign === "subscript") {
            chunks.push(`<sub>${text}</sub>`);
          } else {
            chunks.push(text);
          }
        }
        if (run.getElementsByTagNameNS("*", "tab").length) {
          chunks.push(" ");
        }
        if (run.getElementsByTagNameNS("*", "br").length) {
          chunks.push("\n");
        }
      });
      return chunks.join("").replace(/[ \t]{2,}/g, " ").trim();
    })
    .filter(Boolean)
    .join("\n");
};

const extractDocxText = async (arrayBuffer) => {
  const bytes = new Uint8Array(arrayBuffer);
  if (!bytesStartWithZipHeader(bytes)) {
    throw new Error("This does not look like a valid DOCX file.");
  }
  const documentBytes = await readZipEntryBytes(arrayBuffer, "word/document.xml");
  return docxXmlToText(decodeTextBytes(documentBytes));
};

// Lists every zip entry whose name matches `predicate`, independent of readZipEntryBytes
// (which only ever reads one named entry) so DOCX image extraction can't affect the
// existing, already-working text-import path.
const listZipEntries = async (arrayBuffer, predicate) => {
  const view = new DataView(arrayBuffer);
  const bytes = new Uint8Array(arrayBuffer);
  let eocdOffset = -1;
  for (let offset = bytes.length - 22; offset >= 0; offset -= 1) {
    if (view.getUint32(offset, true) === 0x06054b50) {
      eocdOffset = offset;
      break;
    }
  }
  if (eocdOffset < 0) return [];

  const entryCount = view.getUint16(eocdOffset + 10, true);
  const centralDirectoryOffset = view.getUint32(eocdOffset + 16, true);
  let offset = centralDirectoryOffset;
  const matches = [];

  for (let index = 0; index < entryCount; index += 1) {
    if (view.getUint32(offset, true) !== 0x02014b50) break;
    const compressionMethod = view.getUint16(offset + 10, true);
    const compressedSize = view.getUint32(offset + 20, true);
    const fileNameLength = view.getUint16(offset + 28, true);
    const extraLength = view.getUint16(offset + 30, true);
    const commentLength = view.getUint16(offset + 32, true);
    const localHeaderOffset = view.getUint32(offset + 42, true);
    const fileName = decodeTextBytes(bytes.slice(offset + 46, offset + 46 + fileNameLength));

    if (predicate(fileName)) {
      try {
        if (view.getUint32(localHeaderOffset, true) === 0x04034b50) {
          const localNameLength = view.getUint16(localHeaderOffset + 26, true);
          const localExtraLength = view.getUint16(localHeaderOffset + 28, true);
          const dataStart = localHeaderOffset + 30 + localNameLength + localExtraLength;
          const compressedBytes = bytes.slice(dataStart, dataStart + compressedSize);
          let entryBytes = null;
          if (compressionMethod === 0) {
            entryBytes = compressedBytes;
          } else if (compressionMethod === 8 && typeof DecompressionStream !== "undefined") {
            const stream = new Blob([compressedBytes]).stream().pipeThrough(new DecompressionStream("deflate-raw"));
            entryBytes = new Uint8Array(await new Response(stream).arrayBuffer());
          }
          if (entryBytes) matches.push({ name: fileName, bytes: entryBytes });
        }
      } catch {
        // Skip an entry this browser can't decompress rather than failing the whole import.
      }
    }

    offset += 46 + fileNameLength + extraLength + commentLength;
  }

  return matches;
};

const IMAGE_EXTENSION_MIME = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  bmp: "image/bmp",
  webp: "image/webp",
};

const extractDocxImages = async (arrayBuffer, baseName) => {
  const entries = await listZipEntries(arrayBuffer, (name) => /^word\/media\//i.test(name));
  const images = [];
  entries.forEach((entry, index) => {
    const ext = getFileExtension(entry.name);
    const mime = IMAGE_EXTENSION_MIME[ext];
    if (!mime) return; // Skip formats browsers can't render inline (e.g. EMF/WMF).
    images.push(new File([entry.bytes], `${baseName}-image-${index + 1}.${ext}`, { type: mime }));
  });
  return images;
};

const pdfImageDataToFile = async (imageData, name) => {
  const { width, height, kind, data } = imageData || {};
  if (!width || !height || !data) return null;
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext("2d");
  const output = ctx.createImageData(width, height);
  const pixels = output.data;
  if (kind === 3) {
    // RGBA_32BPP
    pixels.set(data.subarray ? data.subarray(0, pixels.length) : data);
  } else if (kind === 2) {
    // RGB_24BPP
    for (let i = 0, j = 0; j < pixels.length; i += 3, j += 4) {
      pixels[j] = data[i];
      pixels[j + 1] = data[i + 1];
      pixels[j + 2] = data[i + 2];
      pixels[j + 3] = 255;
    }
  } else if (kind === 1) {
    // GRAYSCALE_1BPP, packed 8 pixels per byte
    const bytesPerRow = Math.ceil(width / 8);
    for (let y = 0; y < height; y += 1) {
      for (let x = 0; x < width; x += 1) {
        const byte = data[y * bytesPerRow + (x >> 3)] || 0;
        const value = ((byte >> (7 - (x % 8))) & 1) ? 255 : 0;
        const j = (y * width + x) * 4;
        pixels[j] = value;
        pixels[j + 1] = value;
        pixels[j + 2] = value;
        pixels[j + 3] = 255;
      }
    }
  } else {
    return null; // Unsupported colorspace (e.g. JPX/CMYK) - skip rather than render garbage.
  }
  ctx.putImageData(output, 0, 0);
  const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
  return blob ? new File([blob], name, { type: "image/png" }) : null;
};

const extractPdfImages = async (pdfjsLib, pdf, baseName) => {
  const images = [];
  const seen = new Set();
  for (let pageNumber = 1; pageNumber <= pdf.numPages; pageNumber += 1) {
    let page;
    let opList;
    try {
      page = await pdf.getPage(pageNumber);
      opList = await page.getOperatorList();
    } catch {
      continue;
    }
    for (let i = 0; i < opList.fnArray.length; i += 1) {
      if (opList.fnArray[i] !== pdfjsLib.OPS.paintImageXObject) continue;
      const objId = opList.argsArray[i]?.[0];
      if (!objId || seen.has(objId)) continue;
      seen.add(objId);
      try {
        const imageData = await new Promise((resolve, reject) => {
          try {
            page.objs.get(objId, resolve);
          } catch (getError) {
            reject(getError);
          }
        });
        const file = await pdfImageDataToFile(imageData, `${baseName}-p${pageNumber}-image-${images.length + 1}.png`);
        if (file) images.push(file);
      } catch {
        // Skip images pdf.js couldn't decode (unsupported filter/colorspace) rather than failing the import.
      }
    }
  }
  return images;
};

const readImportFileText = async (file) => {
  const extension = getFileExtension(file.name);
  const arrayBuffer = await file.arrayBuffer();
  const bytes = new Uint8Array(arrayBuffer);
  if (extension === "pdf" || bytesStartWithPdfHeader(bytes)) {
    return extractPdfText(arrayBuffer);
  }
  if (WORD_IMPORT_EXTENSIONS.has(extension) || bytesStartWithZipHeader(bytes)) {
    return extractDocxText(arrayBuffer);
  }
  if (extension === "tdx") {
    const text = decodeReadableText(bytes);
    if (text) return text;
    const decompressedText = await tryDecompressText(bytes);
    if (decompressedText) return decompressedText;
    throw new Error("This TDX file is compressed or proprietary and could not be converted to text in the browser.");
  }
  if (TEXT_IMPORT_EXTENSIONS.has(extension) || file.type.startsWith("text/") || !extension) {
    const text = decodeReadableText(bytes);
    if (text) return text;
    const decompressedText = await tryDecompressText(bytes);
    if (decompressedText) return decompressedText;
    throw new Error("This file is not readable as text. Convert it to TXT, CSV, or DOCX and try again.");
  }
  const text = decodeReadableText(bytes);
  if (text) return text;
  const decompressedText = await tryDecompressText(bytes);
  if (decompressedText) return decompressedText;
  throw new Error("This file is not readable as text. Convert it to TXT, CSV, or DOCX and try again.");
};

const splitCsvLine = (line, delimiter = ",") => {
  const cells = [];
  let current = "";
  let quoted = false;
  for (let index = 0; index < line.length; index += 1) {
    const char = line[index];
    const next = line[index + 1];
    if (char === '"' && quoted && next === '"') {
      current += '"';
      index += 1;
    } else if (char === '"') {
      quoted = !quoted;
    } else if (char === delimiter && !quoted) {
      cells.push(current.trim());
      current = "";
    } else {
      current += char;
    }
  }
  cells.push(current.trim());
  return cells;
};

const normalizeAnswerIndex = (answer, options) => {
  const cleaned = String(answer || "").trim();
  if (!cleaned) return 0;
  const upper = cleaned.toUpperCase();
  if (/^[A-Z]$/.test(upper)) {
    const index = upper.charCodeAt(0) - 65;
    return index >= 0 && index < options.length ? index : 0;
  }
  const numeric = Number(cleaned);
  if (Number.isInteger(numeric) && numeric >= 1 && numeric <= options.length) {
    return numeric - 1;
  }
  const exact = options.findIndex((option) => option.trim().toLowerCase() === cleaned.toLowerCase());
  return exact >= 0 ? exact : 0;
};

const buildImportedQuestion = (item, index) => {
  const options = (item.options || []).map((option) => String(option || "").trim()).filter(Boolean);
  while (options.length < 4) {
    options.push("");
  }
  return {
    id: `import-${Date.now()}-${index}-${Math.random().toString(36).slice(2, 7)}`,
    text: String(item.text || item.question || "").trim(),
    marks: String(item.points || item.marks || 1),
    options,
    correctIndex: normalizeAnswerIndex(item.correct_answer ?? item.answer ?? item.correctIndex, options),
    explanation: String(item.explanation || item.note || "").trim(),
    sourceLabel: item.sourceLabel || "Imported file",
  };
};

const parseJsonQuestions = (rawText) => {
  const parsed = JSON.parse(rawText);
  const rows = Array.isArray(parsed) ? parsed : parsed.questions;
  if (!Array.isArray(rows)) {
    throw new Error("JSON must be an array or an object with a questions array.");
  }
  return rows.map((item) => ({
    text: item.text || item.question || item.prompt,
    options: Array.isArray(item.options)
      ? item.options
      : [item.a, item.b, item.c, item.d, item.e].filter((option) => option !== undefined),
    answer: item.answer ?? item.correct_answer ?? item.correct,
    points: item.points || item.marks,
    explanation: item.explanation || item.note,
    sourceLabel: "Imported JSON",
  }));
};

const parseDelimitedQuestions = (rawText) => {
  const lines = rawText.split(/\r?\n/).filter((line) => line.trim());
  if (lines.length < 2) return [];
  const delimiter = lines[0].includes("\t") ? "\t" : ",";
  const headers = splitCsvLine(lines[0], delimiter).map((header) => header.trim().toLowerCase());
  const questionIndex = headers.findIndex((header) => ["question", "text", "prompt"].includes(header));
  const answerIndex = headers.findIndex((header) => ["answer", "correct", "correct_answer"].includes(header));
  if (questionIndex < 0 || answerIndex < 0) return [];
  const optionIndexes = headers
    .map((header, index) => ({ header, index }))
    .filter(({ header }) => ["a", "b", "c", "d", "e", "option_a", "option_b", "option_c", "option_d", "option_e"].includes(header));
  const pointsIndex = headers.findIndex((header) => ["points", "marks", "score"].includes(header));
  const explanationIndex = headers.findIndex((header) => ["explanation", "note", "teacher_note"].includes(header));
  return lines.slice(1).map((line) => {
    const cells = splitCsvLine(line, delimiter);
    return {
      text: cells[questionIndex],
      options: optionIndexes.map(({ index }) => cells[index]).filter(Boolean),
      answer: cells[answerIndex],
      points: pointsIndex >= 0 ? cells[pointsIndex] : 1,
      explanation: explanationIndex >= 0 ? cells[explanationIndex] : "",
      sourceLabel: delimiter === "\t" ? "Imported TSV" : "Imported CSV",
    };
  });
};

const isQuestionStarterLine = (line) => {
  const value = String(line || "").trim();
  if (!value) return false;
  if (/^([A-E])[\).:-]\s+/i.test(value)) return false;
  if (/^(answer|correct|correct answer|explanation|note)\s*[:=-]/i.test(value)) return false;
  if (/^\d+[\).]\s+/.test(value)) return true;
  if (/[?؟]$/.test(value)) return true;
  return value.length > 12;
};

const splitQuestionBlocks = (rawText) => {
  const normalizedLines = String(rawText || "")
    .replace(/\r/g, "")
    .split("\n")
    .map((line) => line.trim())
    .filter(Boolean);
  const blocks = [];
  let current = [];
  let hasOption = false;
  let hasAnswer = false;

  normalizedLines.forEach((line) => {
    const isOption = /^([A-E])[\).:-]\s+/i.test(line);
    const isAnswer = /^(answer|correct|correct answer)\s*[:=-]\s*(.+)$/i.test(line);
    const startsNewNumbered = /^\d+[\).]\s+/.test(line);
    const startsNewUnnumbered = !isOption && !isAnswer && hasOption && (hasAnswer || isQuestionStarterLine(line));

    if (current.length && (startsNewNumbered || startsNewUnnumbered)) {
      blocks.push(current.join("\n"));
      current = [];
      hasOption = false;
      hasAnswer = false;
    }

    current.push(line);
    if (isOption) hasOption = true;
    if (isAnswer) hasAnswer = true;
  });

  if (current.length) {
    blocks.push(current.join("\n"));
  }
  return blocks;
};

const parseTextQuestions = (rawText) => {
  const paragraphBlocks = rawText
    .replace(/\r/g, "")
    .split(/\n\s*\n/)
    .map((block) => block.trim())
    .filter(Boolean);
  const blocks = paragraphBlocks.length > 1 ? paragraphBlocks.flatMap(splitQuestionBlocks) : splitQuestionBlocks(rawText);
  return blocks.map((block) => {
    const lines = block.split("\n").map((line) => line.trim()).filter(Boolean);
    const options = [];
    let answer = "";
    let explanation = "";
    const questionLines = [];
    lines.forEach((line) => {
      const optionMatch = line.match(/^([A-E])[\).:-]\s*(.+)$/i);
      const answerMatch = line.match(/^(answer|correct|correct answer)\s*[:=-]\s*(.+)$/i);
      const explanationMatch = line.match(/^(explanation|note)\s*[:=-]\s*(.+)$/i);
      if (answerMatch) {
        answer = answerMatch[2];
      } else if (explanationMatch) {
        explanation = explanationMatch[2];
      } else if (optionMatch) {
        options.push(optionMatch[2].trim());
      } else {
        questionLines.push(line.replace(/^\d+[\).]\s*/, ""));
      }
    });
    return {
      text: questionLines.join(" ").trim(),
      options,
      answer,
      points: 1,
      explanation,
      sourceLabel: "Imported text",
    };
  });
};

const parseImportedQuestions = (rawText) => {
  const text = String(rawText || "").trim();
  if (!text) {
    throw new Error("Paste questions or choose a file before importing.");
  }
  if (/^PK/.test(text) && text.includes("[Content_Types].xml")) {
    throw new Error("This looks like raw DOCX data. Choose the .docx file instead so it can be converted to text.");
  }
  let parsedRows = [];
  if (/^[\[{]/.test(text)) {
    parsedRows = parseJsonQuestions(text);
  } else {
    parsedRows = parseDelimitedQuestions(text);
    if (!parsedRows.length) {
      parsedRows = parseTextQuestions(text);
    }
  }
  const questions = parsedRows.map(buildImportedQuestion).filter((question) => {
    const filledOptions = question.options.filter(Boolean);
    return question.text.length >= 3 && filledOptions.length >= 2 && filledOptions[question.correctIndex];
  });
  if (!questions.length) {
    throw new Error("No valid MCQ questions found. Check the format and correct answer labels.");
  }
  return questions;
};

const isBlankBuilderQuestion = (question) =>
  !String(question?.text || "").trim() &&
  !(question?.options || []).some((option) => String(option || "").trim()) &&
  !String(question?.explanation || "").trim();

const THEORY_QUESTION_TYPES = new Set(["short_answer", "paragraph", "essay"]);

// question.text is sanitized editor HTML (FormattedTextarea/RichText), not
// plain text - a collapsed question's one-line summary needs the tags
// stripped or it shows raw markup instead of the words a teacher typed.
const questionTextPreview = (html) =>
  String(html || "").replace(/<br\s*\/?>/gi, " ").replace(/<[^>]+>/g, "").replace(/\s+/g, " ").trim();

/* A composition is an essay - one long written response against a topic - so it
   is stored as `essay`, the type the backend, the grading queue and the student
   apps already understand. What it gets here is its own way in: a roomier
   instructions box and its own label, rather than a new question_type that
   every consumer of this data would have to learn. */
const COMPOSITION_KIND = "composition";

const isCompositionQuestion = (question) =>
  question?.kind === COMPOSITION_KIND && (question?.questionType || "") === "essay";

const QUESTION_TYPE_LABELS = {
  mcq: "Objective (MCQ)",
  true_false: "True / False",
  short_answer: "Theory - Short Answer",
  paragraph: "Theory - Paragraph",
  essay: "Theory - Essay",
};

const newBuilderQuestion = (questionType = "mcq", extra = {}) => ({
  id: Date.now() + Math.random(),
  questionType,
  text: "",
  marks: "1",
  options: ["", "", "", ""],
  correctIndex: 0,
  explanation: "",
  groupKey: "",
  group: { title: "", group_type: "passage", passage_text: "", imagePreview: "" },
  questionImagePreview: "",
  questionAttachmentName: "",
  kind: "",
  saveToBank: false,
  ...extra,
});

const questionMarkValue = (question) => {
  const parsed = Number(question?.marks);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 0;
};

const sumQuestionMarks = (list) => (list || []).reduce((total, item) => total + questionMarkValue(item), 0);

const filePreviewUrl = (file) => (file ? URL.createObjectURL(file) : "");

const makeDateTime = (value) => {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : date.toISOString();
};

// Shared by the manual Save/Publish flow and auto-save so the two request
// bodies can never drift apart. `id` carries the real DB Question id for a
// question that's already been synced (server-loaded, or created by an
// earlier auto-save tick) - the backend upserts by this id instead of always
// creating a new row. Brand-new, never-synced questions use the
// Date.now()+Math.random() float id newBuilderQuestion() assigns locally,
// which is never an integer, so it's simply omitted here.
function buildPreparedQuestion(question) {
  const questionType = question.questionType || "mcq";
  const isTheory = THEORY_QUESTION_TYPES.has(questionType);
  const options = isTheory ? [] : (question.options || []).map((option) => option.trim()).filter(Boolean);
  const groupKey = question.groupKey || "";
  return {
    id: Number.isInteger(question.id) ? question.id : undefined,
    text: question.text.trim(),
    question_type: questionType,
    points: Number(question.marks) || 1,
    options,
    correct_answer: isTheory ? "" : (question.options || [])[Number(question.correctIndex)]?.trim() || "",
    explanation: question.explanation?.trim() || "",
    source_question_id: question.cbtBankQuestionId || undefined,
    // Honors the checkbox even for a question picked from the bank - it
    // only ever sat in the bank it was picked FROM (one subject/class
    // pair), and this exam can be a different subject or class, so ticking
    // the box here means "also file it under this exam's own bank" and
    // must not be silently dropped. The backend's own save is already
    // idempotent (QuestionBank.questions is a ManyToMany), so re-adding it
    // to the same bank it already came from is harmless too.
    save_to_bank: !isTheory && Boolean(question.saveToBank),
    question_image_field: question.questionImageFile ? `question_image_${question.id}` : "",
    question_attachment_field: question.questionAttachmentFile ? `question_attachment_${question.id}` : "",
    group_key: groupKey,
    group: groupKey
      ? {
          key: groupKey,
          title: question.group?.title || "",
          group_type: question.group?.group_type || "passage",
          passage_text: question.group?.passage_text || "",
          image_field: question.group?.imageFile ? `passage_image_${groupKey}` : "",
        }
      : null,
  };
}

export function TeacherExamManager({
  questionTemplates = [],
  pendingSubmissions = [],
  classes = [],
  onCreateQuestion,
  onGradeSubmission,
}) {
  const [questionForm, setQuestionForm] = useState({
    title: "",
    description: "",
    classId: "",
    dueDate: "",
    maxScore: "100",
  });
  const [questionFeedback, setQuestionFeedback] = useState("");
  const [isSubmittingQuestion, setIsSubmittingQuestion] = useState(false);
  const [gradingStatus, setGradingStatus] = useState({});

  const handleQuestionSubmit = async (event) => {
    event.preventDefault();
    setQuestionFeedback("");
    if (!questionForm.title.trim() || !questionForm.classId) {
      setQuestionFeedback("Provide a title and select a class.");
      return;
    }
    setIsSubmittingQuestion(true);
    try {
      await onCreateQuestion({
        title: questionForm.title.trim(),
        description: questionForm.description.trim(),
        class_id: questionForm.classId,
        due_date: questionForm.dueDate || undefined,
        max_score: Number(questionForm.maxScore) || 0,
      });
      setQuestionFeedback("Question added.");
      setQuestionForm({ title: "", description: "", classId: "", dueDate: "", maxScore: "100" });
    } catch (submitError) {
      setQuestionFeedback(submitError.message || "Could not save the question.");
    } finally {
      setIsSubmittingQuestion(false);
    }
  };

  const handleGrade = async (submissionId, payload) => {
    setGradingStatus((prev) => ({ ...prev, [submissionId]: { busy: true } }));
    try {
      await onGradeSubmission(submissionId, payload);
      setGradingStatus((prev) => ({ ...prev, [submissionId]: { busy: false, success: true } }));
    } catch (gradeError) {
      setGradingStatus((prev) => ({
        ...prev,
        [submissionId]: {
          busy: false,
          error: gradeError.message || "Could not save grade.",
        },
      }));
    }
  };

  return (
    <article className="app-panel exam-manager">
      <h3>Exam question builder</h3>
      <form className="panel-form" onSubmit={handleQuestionSubmit}>
        <div className="panel-form-grid">
          <label className="panel-field">
            Title
            <input
              value={questionForm.title}
              onChange={(event) => setQuestionForm((prev) => ({ ...prev, title: event.target.value }))}
            />
          </label>
          <label className="panel-field">
            Class
            <select
              value={questionForm.classId}
              onChange={(event) => setQuestionForm((prev) => ({ ...prev, classId: event.target.value }))}
            >
              <option value="">Select class</option>
              {classes.map((item) => (
              <option key={item.id} value={item.id}>
                  {item.label || item.name}
                </option>
              ))}
            </select>
          </label>
          <label className="panel-field">
            Due date
            <input
              type="date"
              value={questionForm.dueDate}
              onChange={(event) => setQuestionForm((prev) => ({ ...prev, dueDate: event.target.value }))}
            />
          </label>
          <label className="panel-field">
            Max score
            <input
              type="number"
              min="0"
              value={questionForm.maxScore}
              onChange={(event) => setQuestionForm((prev) => ({ ...prev, maxScore: event.target.value }))}
            />
          </label>
          <label className="panel-field full">
            Description
            <FormattedTextarea
              value={questionForm.description}
              onChange={(event) => setQuestionForm((prev) => ({ ...prev, description: event.target.value }))}
            />
          </label>
        </div>
        {questionFeedback ? <p className="form-feedback success">{questionFeedback}</p> : null}
        <div className="panel-form-actions">
          <button type="submit" disabled={isSubmittingQuestion}>
            {isSubmittingQuestion ? <><Spinner size={14} /> Saving...</> : "Save question"}
          </button>
        </div>
      </form>
      <section className="panel-list">
        <h4>Question templates</h4>
        {questionTemplates.length === 0 ? (
          <p className="panel-empty">No questions yet.</p>
        ) : (
          questionTemplates.map((item) => (
            <div key={item.id} className="message-item">
              <div className="message-head">
                <p>{item.title}</p>
                <small>{formatDate(item.created_at)}</small>
              </div>
              <span className="message-meta">
                {item.class_name} • {item.difficulty || "Standard"} • {item.max_score ?? "-"} pts
              </span>
              <p className="message-body">{item.description}</p>
            </div>
          ))
        )}
      </section>
      <section className="panel-list">
        <h4>Mark submissions</h4>
        {pendingSubmissions.length === 0 ? (
          <p className="panel-empty">No submissions awaiting review.</p>
        ) : (
          pendingSubmissions.map((submission) => (
            <div key={submission.id} className="message-item">
              <div className="message-head">
                <p>
                  {submission.student_name} • {submission.exam_title || submission.question_title}
                </p>
                <small>{formatDate(submission.submitted_at)}</small>
              </div>
              <span className="message-meta">
                Class: {submission.class_name} • {submission.status || "Pending"}
              </span>
              <p className="message-body">{submission.answer_preview || submission.answer_body}</p>
              <form
                className="panel-form"
                onSubmit={(event) => {
                  event.preventDefault();
                  const score = Number(event.target.score.value);
                  const comment = event.target.comment.value.trim();
                  handleGrade(submission.id, { score, comment });
                }}
              >
                <div className="panel-form-grid">
                  <label className="panel-field">
                    Score
                    <input name="score" type="number" min="0" defaultValue={submission.score ?? ""} />
                  </label>
                  <label className="panel-field full">
                    Feedback
                    <textarea name="comment" defaultValue={submission.feedback || ""} />
                  </label>
                </div>
                {gradingStatus[submission.id]?.error ? (
                  <p className="form-feedback error">{gradingStatus[submission.id].error}</p>
                ) : null}
                {gradingStatus[submission.id]?.success ? (
                  <p className="form-feedback success">Score saved.</p>
                ) : null}
                <div className="panel-form-actions">
                  <button type="submit" enabled={gradingStatus[submission.id]?.busy}>
                    {gradingStatus[submission.id]?.busy ? "Saving..." : "Save score"}
                  </button>
                </div>
              </form>
            </div>
          ))
        )}
      </section>
    </article>
  );
}

export function TeacherExamBuilder({
  session,
  classOptions = [],
  subjectOptions = [],
  teacherName = "",
  initialExam = null,
  onCreateExam,
  onUpdateExam,
  onBackToList,
  onStartNewExam,
}) {
  const [activeSection, setActiveSection] = useState("details");
  const [form, setForm] = useState({
    title: "Mid Term Examination",
    code: "",
    description: "",
    classIds: [],
    subjectId: "",
    examFormat: "objective",
    startDate: "",
    endDate: "",
    duration: "120",
    instructions: "1. Read all questions carefully before answering.\n2. All questions are compulsory.\n3. Do not refresh or close the browser during the exam.\n4. Submit the exam before the time is over.",
    randomizeQuestions: true,
    showResults: false,
  });
  const [sections, setSections] = useState([{ id: 1, title: "Section A", marks: "50" }]);
  const [questions, setQuestions] = useState([
    { ...newBuilderQuestion(), id: 1 },
  ]);
  // Accordion: at most one question editor open at a time, matching how a
  // teacher actually works through an exam (write/edit one question, move to
  // the next) instead of a long page of every card open simultaneously.
  const [expandedQuestionId, setExpandedQuestionId] = useState(questions[0]?.id ?? null);
  const toggleQuestionExpanded = useCallback((id) => {
    setExpandedQuestionId((prev) => (prev === id ? null : id));
  }, []);
  const [myBankQuestions, setMyBankQuestions] = useState([]);
  const [myBankLoading, setMyBankLoading] = useState(false);
  const [myBankError, setMyBankError] = useState("");
  const [centralBoards, setCentralBoards] = useState([]);
  const [centralBoard, setCentralBoard] = useState("");
  const [centralSubjects, setCentralSubjects] = useState([]);
  const [centralSubject, setCentralSubject] = useState("");
  const [centralTopics, setCentralTopics] = useState([]);
  const [centralTopicId, setCentralTopicId] = useState("");
  const [centralCount, setCentralCount] = useState("10");
  const [centralImporting, setCentralImporting] = useState(false);
  const [centralError, setCentralError] = useState("");
  const [importText, setImportText] = useState("");
  const [importFeedback, setImportFeedback] = useState("");
  const [importError, setImportError] = useState("");
  const [extractedImages, setExtractedImages] = useState([]);
  // Which of the three "bring in questions from elsewhere" panels (my bank /
  // central bank / paste-upload) is open, if any - collapses them behind one
  // dropdown instead of showing all three permanently, since most exams only
  // ever use one. "" means none open (just write questions below).
  const [importSource, setImportSource] = useState("");
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [pendingRemoval, setPendingRemoval] = useState(null);
  const [isPublished, setIsPublished] = useState(Boolean(initialExam?.is_published));
  const [pendingPublish, setPendingPublish] = useState(false);
  const [publishing, setPublishing] = useState(false);
  const [interfaceStyle, setInterfaceStyle] = useState(initialExam?.interface_style || "classic");
  const isNonK12School = (session?.school?.school_type || session?.school?.schoolType || "k12") === "non_k12";

  // The single source of truth for "does this exam already exist
  // server-side" - starts from initialExam?.id, and setExamId below updates
  // it the moment a manual Save/Publish creates the row for a brand-new
  // exam, so a second click PATCHes that same row instead of creating
  // another one.
  const [examId, setExamId] = useState(initialExam?.id || null);
  const currentExamId = examId || initialExam?.id || null;
  const isEditing = Boolean(currentExamId);
  const userId = session?.user?.id || "anon";

  // Keep the "resume this draft on next visit" pointer in sync with
  // whichever exam this builder instance is actually attached to right now.
  useEffect(() => {
    if (currentExamId) setLastActiveExamId(userId, currentExamId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentExamId, userId]);

  const selectedClassLabels = classOptions
    .filter((item) => (form.classIds || []).map(String).includes(String(item.id)))
    .map((item) => item.label || item.name);
  const selectedSubject = subjectOptions.find((item) => String(item.id) === String(form.subjectId));
  const canPublishExam = ["school_admin", "principal", "super_admin"].includes(session?.user?.role);
  const builderSections = [
    ["details", "Details"],
    ["sections", "Sections"],
    ["questions", "Questions"],
    ["settings", "Settings"],
    ["review", "Review"],
  ];

  const setField = (field, value) => setForm((previous) => ({ ...previous, [field]: value }));
  const dateTimeLocalValue = (value) => {
    if (!value) return "";
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "";
    const month = String(date.getMonth() + 1).padStart(2, "0");
    const day = String(date.getDate()).padStart(2, "0");
    const hours = String(date.getHours()).padStart(2, "0");
    const minutes = String(date.getMinutes()).padStart(2, "0");
    return `${date.getFullYear()}-${month}-${day}T${hours}:${minutes}`;
  };
  const manualDuration = Number(form.duration) || 0;
  const normalizeBankQuestion = (item) => {
    // Preserve however many options the bank question actually has (teachers
    // can add/remove options in the editor now) rather than forcing every
    // question to exactly 4 - only pad up to the backend's real minimum of 2.
    const options = [...(item.options || [])];
    while (options.length < 2) {
      options.push("");
    }
    const correctIndex = Math.max(0, options.findIndex((option) => option === item.correct_answer));
      return {
        id: `bank-${item.id}-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        cbtBankQuestionId: item.id,
        sourceLabel: item.bank_name || "CBT question bank",
        text: item.text || "",
        marks: String(item.points || 1),
        options,
        correctIndex,
        explanation: item.explanation || "",
        groupKey: item.group?.id ? `bank-group-${item.group.id}` : "",
        group: item.group
          ? { ...item.group, imagePreview: item.group.image || "" }
          : { title: "", group_type: "passage", passage_text: "", imagePreview: "" },
        questionImagePreview: item.image || "",
      };
  };
  useEffect(() => {
    if (!session) return;
    let cancelled = false;
    setMyBankLoading(true);
    setMyBankError("");
    const bankParams = new URLSearchParams();
    if (form.subjectId) bankParams.set("subject_id", form.subjectId);
    // Several classes may be selected (multi-class create) - the bank filter
    // only narrows suggestions, so the first picked class is a fine stand-in.
    if (form.classIds?.[0]) bankParams.set("class_id", form.classIds[0]);
    const params = bankParams.toString() ? `?${bankParams.toString()}` : "";
    requestJson(session, "GET", `/api/app/exams/question-bank/${params}`)
      .then((result) => {
        if (cancelled) return;
        setMyBankQuestions((result.questions || []).filter((item) => item.question_type === "mcq"));
      })
      .catch((err) => {
        if (cancelled) return;
        setMyBankQuestions([]);
        setMyBankError(err.message || "Could not load your question bank.");
      })
      .finally(() => {
        if (!cancelled) setMyBankLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [session, form.subjectId, form.classIds]);

  const addFromMyBank = (item) => {
    const bankQuestion = normalizeBankQuestion(item);
    setQuestions((previous) => [...previous, bankQuestion]);
    setExpandedQuestionId(bankQuestion.id);
    setFeedback("Question added from your bank.");
    setError("");
  };

  useEffect(() => {
    if (!session) return;
    (async () => {
      try {
        const result = await requestJson(session, "GET", "/api/app/exams/question-bank/sections/");
        setCentralBoards(result.boards || []);
      } catch {
        setCentralBoards([]);
      }
    })();
  }, [session]);

  useEffect(() => {
    setCentralSubject("");
    setCentralSubjects([]);
    setCentralTopicId("");
    setCentralTopics([]);
    if (!session || !centralBoard) return;
    (async () => {
      try {
        const result = await requestJson(session, "GET", `/api/app/exams/question-bank/sections/subjects/?board=${encodeURIComponent(centralBoard)}`);
        setCentralSubjects(result.subjects || []);
      } catch (loadError) {
        setCentralError(loadError.message || "Could not load subjects for that board.");
      }
    })();
  }, [session, centralBoard]);

  useEffect(() => {
    setCentralTopicId("");
    setCentralTopics([]);
    if (!session || !centralBoard || !centralSubject) return;
    (async () => {
      try {
        const params = new URLSearchParams({ board: centralBoard, subject: centralSubject });
        const result = await requestJson(session, "GET", `/api/app/exams/question-bank/sections/topics/?${params.toString()}`);
        setCentralTopics(result.topics || []);
      } catch (loadError) {
        setCentralError(loadError.message || "Could not load topics for that subject.");
      }
    })();
  }, [session, centralBoard, centralSubject]);

  const handleCentralImport = async () => {
    const count = Number(centralCount);
    if (!centralBoard || !centralSubject || !centralTopicId) {
      setCentralError("Select a board, subject, and topic first.");
      return;
    }
    if (!Number.isInteger(count) || count < 1) {
      setCentralError("Enter how many questions you want.");
      return;
    }
    setCentralError("");
    setCentralImporting(true);
    try {
      const excludeIds = questions.map((item) => item.cbtBankQuestionId).filter(Boolean);
      const result = await requestJson(session, "POST", "/api/app/exams/question-bank/import/", {
        board: centralBoard,
        subject: centralSubject,
        topic_id: centralTopicId,
        count,
        exclude_ids: excludeIds,
      });
      const imported = (result.questions || []).map(normalizeBankQuestion);
      setQuestions((previous) => [...previous, ...imported]);
      setFeedback(`${imported.length} question${imported.length === 1 ? "" : "s"} imported from the central bank.`);
      setError("");
    } catch (importError) {
      setCentralError(importError.message || "Could not import questions from the central bank.");
    } finally {
      setCentralImporting(false);
    }
  };

  useEffect(() => {
    if (!initialExam) {
      return;
    }
    setForm({
      title: initialExam.title || "",
      code: initialExam.code || "",
      description: initialExam.description || "",
      classIds: initialExam.class_id ? [String(initialExam.class_id)] : [],
      subjectId: initialExam.subject_id || "",
      examFormat: initialExam.exam_format || "objective",
      startDate: dateTimeLocalValue(initialExam.start_date),
      endDate: dateTimeLocalValue(initialExam.end_date),
      duration: String(initialExam.duration_minutes || 60),
      instructions: initialExam.instructions || "",
      randomizeQuestions: Boolean(initialExam.shuffle_questions),
      showResults: Boolean(initialExam.show_results_immediately),
    });
    setIsPublished(Boolean(initialExam.is_published));
    const loadedQuestions = (initialExam.questions || []).map((question, index) => {
      // Preserve however many options this saved question actually has
      // (teachers can add/remove options now) rather than forcing every
      // question to exactly 4 - only pad up to the backend's real minimum of 2.
      const options = [...(question.options || [])];
      while (options.length < 2) {
        options.push("");
      }
      const correctIndex = Math.max(0, options.findIndex((option) => option === question.correct_answer));
      return {
        id: question.id || index + 1,
        questionType: question.question_type || "mcq",
        text: question.text || "",
        marks: String(question.points || 1),
        options,
        correctIndex,
        explanation: question.explanation || "",
        cbtBankQuestionId: question.source_question_id || null,
        sourceLabel: question.source_question_id ? "CBT question bank" : "",
        groupKey: question.group?.id ? `group-${question.group.id}` : "",
        group: question.group
          ? { ...question.group, imagePreview: question.group.image || "" }
          : { title: "", group_type: "passage", passage_text: "", imagePreview: "" },
        questionImagePreview: question.image || "",
        questionAttachmentName: question.attachment ? question.attachment.split("/").pop() : "",
      };
    });
    const nextQuestions = loadedQuestions.length ? loadedQuestions : [{ ...newBuilderQuestion(), id: 1 }];
    setQuestions(nextQuestions);
    setExpandedQuestionId(nextQuestions[0]?.id ?? null);
    setSections([{ id: 1, title: "Section A", marks: String(initialExam.duration_minutes || 50) }]);
    setActiveSection("details");
    setFeedback("");
    setError("");
  }, [initialExam]);

  // Shared by Save Draft and Publish Exam - `requireQuestions` is the only
  // difference between them: a draft is allowed to have zero/incomplete
  // questions, publishing is not. Returns the prepared questions array when
  // valid, or null after already setting the error message and jumping to
  // the offending section.
  const validateExamForm = ({ requireQuestions }) => {
    if (!form.title.trim() || !form.startDate || !form.endDate) {
      setError("Exam title, start date, and end date are required.");
      setActiveSection("details");
      return null;
    }
    const startDate = new Date(form.startDate);
    const endDate = new Date(form.endDate);
    if (Number.isNaN(startDate.getTime()) || Number.isNaN(endDate.getTime()) || endDate <= startDate) {
      setError("Exam end date must be after the start date.");
      setActiveSection("details");
      return null;
    }
    if (manualDuration <= 0) {
      setError("Exam duration must be greater than zero.");
      setActiveSection("details");
      return null;
    }
    const preparedQuestions = questions.map(buildPreparedQuestion);
    if (requireQuestions && preparedQuestions.length === 0) {
      setError("Add at least one question before publishing.");
      setActiveSection("questions");
      return null;
    }
    const invalidQuestion = preparedQuestions.find((question) => {
      if (!question.text) return true;
      if (THEORY_QUESTION_TYPES.has(question.question_type)) return false;
      return question.options.length < 2 || !question.correct_answer;
    });
    if (invalidQuestion) {
      setError(
        THEORY_QUESTION_TYPES.has(invalidQuestion.question_type)
          ? "Every theory question needs its question text."
          : "Each objective question needs text, at least two options, and a selected correct answer."
      );
      setActiveSection("questions");
      return null;
    }
    return preparedQuestions;
  };

  const buildExamPayload = (preparedQuestions) => ({
    title: form.title.trim(),
    // class_id (the first picked class) is what an edit (PATCH, one existing
    // exam) reads; class_ids (every class picked) is what a brand-new
    // exam's create POST reads to fan out into one independent exam per
    // class - see create_exam in users/app_views.py. Sending both is safe:
    // whichever endpoint actually receives the request reads only its own field.
    class_id: (form.classIds && form.classIds[0]) || "",
    class_ids: form.classIds || [],
    subject_id: form.subjectId || "",
    exam_format: form.examFormat || "objective",
    start_date: makeDateTime(form.startDate),
    end_date: makeDateTime(form.endDate),
    duration_minutes: manualDuration,
    assessment_type: "exam",
    instructions: form.instructions,
    shuffle_questions: form.randomizeQuestions,
    show_results_immediately: false,
    questions: preparedQuestions,
  });

  // POSTs to create the exam the first time (no currentExamId yet), PATCHes
  // by currentExamId every time after. The moment a create succeeds,
  // setExamId records the new id locally so the very next call - even
  // before initialExam is re-fetched from the parent - PATCHes instead of
  // POSTing again, which is what a second "Save Exam" click needs to not
  // create a duplicate exam.
  const submitExamPayload = async (payload) => {
    const hasFiles = questions.some((question) => question.questionImageFile || question.questionAttachmentFile || question.group?.imageFile);
    let requestPayload = payload;
    if (hasFiles) {
      const formData = new FormData();
      Object.entries(payload).forEach(([key, value]) => {
        formData.append(key, key === "questions" || key === "class_ids" ? JSON.stringify(value) : value);
      });
      const addedPassageImages = new Set();
      questions.forEach((question) => {
        if (question.questionImageFile) {
          formData.append(`question_image_${question.id}`, question.questionImageFile);
        }
        if (question.questionAttachmentFile) {
          formData.append(`question_attachment_${question.id}`, question.questionAttachmentFile);
        }
        if (question.groupKey && question.group?.imageFile && !addedPassageImages.has(question.groupKey)) {
          formData.append(`passage_image_${question.groupKey}`, question.group.imageFile);
          addedPassageImages.add(question.groupKey);
        }
      });
      requestPayload = formData;
    }
    if (currentExamId) return onUpdateExam(currentExamId, requestPayload);
    const result = await onCreateExam(requestPayload);
    if (result?.exam?.id) setExamId(result.exam.id);
    return result;
  };

  // Content-only: never touches is_published (so this never un-publishes an
  // already-live exam, and never publishes a new one either) and never
  // notifies admins - that is Publish Exam's job, below.
  const handleSaveExam = async () => {
    setError("");
    setFeedback("");
    const preparedQuestions = validateExamForm({ requireQuestions: false });
    if (!preparedQuestions) return;

    setSaving(true);
    try {
      const payload = buildExamPayload(preparedQuestions);
      const result = await submitExamPayload(payload);
      setFeedback(result?.message || "Draft saved successfully.");
    } catch (saveError) {
      setError(saveError.message || "Could not save exam.");
    } finally {
      setSaving(false);
    }
  };

  // Validates and opens the confirmation modal; confirmPublishExam (below)
  // does the actual publish once the admin/teacher confirms.
  const handlePublishExam = () => {
    setError("");
    setFeedback("");
    if (!validateExamForm({ requireQuestions: true })) return;
    setPendingPublish(true);
  };

  const confirmPublishExam = async () => {
    setPendingPublish(false);
    const preparedQuestions = validateExamForm({ requireQuestions: true });
    if (!preparedQuestions) return;

    setPublishing(true);
    try {
      const payload = buildExamPayload(preparedQuestions);
      // Mutually exclusive by role: an admin's PATCH/POST is the one thing
      // that actually flips is_published; a teacher's is always rejected/
      // clamped server-side, so their action is expressed as notify_admin
      // instead - see review_result_batch-style separation in exam_detail.
      if (canPublishExam) {
        payload.is_published = true;
        payload.interface_style = interfaceStyle;
      } else {
        payload.notify_admin = true;
      }
      const result = await submitExamPayload(payload);
      const savedExam = result?.exam || {};
      if (savedExam.id) clearLastActiveExamId(userId);
      if (canPublishExam) setIsPublished(true);
      // No PIN to generate or share - a student gets in with just their
      // Student ID (see StudentCbtEntryView in exams/exam_views.py).
      setFeedback(result?.message || (canPublishExam ? "Exam published successfully." : "Exam sent to admin for publishing."));
    } catch (publishError) {
      setError(publishError.message || "Could not publish exam.");
    } finally {
      setPublishing(false);
    }
  };

  // Recomputed from the questions array on every render, so removing, adding or
  // re-marking a question keeps the total honest without any extra bookkeeping.
  const totalMarks = sumQuestionMarks(questions);

  const addSection = () => {
    setSections((previous) => [...previous, { id: Date.now(), title: `Section ${String.fromCharCode(65 + previous.length)}`, marks: "10" }]);
  };

  const addQuestion = (questionType = "mcq", extra = {}) => {
    const question = newBuilderQuestion(questionType, extra);
    setQuestions((previous) => [...previous, question]);
    setExpandedQuestionId(question.id);
  };

  /* Removing a question needs no renumbering or re-totalling code of its own:
     the numbers are rendered from the array index and the total is summed from
     the array on every render, so dropping the item is the whole update. The
     exam is only persisted by the existing Save, so this stays local until the
     teacher saves - same as adding or editing a question. */
  const removeQuestion = (questionId) => {
    setQuestions((previous) => previous.filter((item) => item.id !== questionId));
    setPendingRemoval(null);
    setFeedback("Question removed. Save the exam to keep this change.");
    setError("");
  };

  const duplicateQuestion = (questionId) => {
    setQuestions((previous) => {
      const sourceIndex = previous.findIndex((item) => item.id === questionId);
      if (sourceIndex === -1) return previous;
      const copy = {
        ...previous[sourceIndex],
        id: Date.now() + Math.random(),
        cbtBankQuestionId: null,
        sourceLabel: "",
        saveToBank: false,
      };
      const next = [...previous];
      next.splice(sourceIndex + 1, 0, copy);
      setExpandedQuestionId(copy.id);
      return next;
    });
  };

  const moveQuestion = (questionId, direction) => {
    setQuestions((previous) => {
      const index = previous.findIndex((item) => item.id === questionId);
      const targetIndex = index + direction;
      if (index === -1 || targetIndex < 0 || targetIndex >= previous.length) return previous;
      const next = [...previous];
      [next[index], next[targetIndex]] = [next[targetIndex], next[index]];
      return next;
    });
  };

  // An MCQ needs at least 2 options (same floor the backend enforces in
  // _clean_exam_questions_payload) - removeOption refuses to go below that
  // rather than letting the teacher save a question that would fail.
  const MIN_MCQ_OPTIONS = 2;

  const addOption = (questionId) => {
    setQuestions((previous) =>
      previous.map((item) => (item.id === questionId ? { ...item, options: [...(item.options || []), ""] } : item))
    );
  };

  const removeOption = (questionId, optionIndex) => {
    setQuestions((previous) =>
      previous.map((item) => {
        if (item.id !== questionId || (item.options || []).length <= MIN_MCQ_OPTIONS) return item;
        const options = item.options.filter((_, index) => index !== optionIndex);
        let correctIndex = Number(item.correctIndex) || 0;
        if (optionIndex === correctIndex) correctIndex = 0;
        else if (optionIndex < correctIndex) correctIndex -= 1;
        return { ...item, options, correctIndex: Math.max(0, Math.min(correctIndex, options.length - 1)) };
      })
    );
  };

  const importStandardQuestions = () => {
    setImportError("");
    setImportFeedback("");
    try {
      const importedQuestions = parseImportedQuestions(importText);
      setQuestions((previous) =>
        previous.length === 1 && isBlankBuilderQuestion(previous[0]) ? importedQuestions : [...previous, ...importedQuestions]
      );
      setImportText("");
      setError("");
      setImportFeedback(`${importedQuestions.length} question${importedQuestions.length === 1 ? "" : "s"} imported.`);
    } catch (importParseError) {
      setImportError(importParseError.message || "Could not import questions.");
    }
  };

  const handleImportFile = async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    try {
      const text = await readImportFileText(file);
      setImportText(text);
      setImportError("");
      setImportFeedback(`${file.name} converted to editable text. Review it, then import.`);
    } catch (fileError) {
      setImportFeedback("");
      setImportError(fileError.message || "Could not read the selected file.");
    }

    // Best-effort image extraction: never blocks or overrides the text-import result above.
    try {
      const extension = getFileExtension(file.name);
      const baseName = file.name.replace(/\.[^.]+$/, "") || "import";
      let images = [];
      if (extension === "docx") {
        images = await extractDocxImages(await file.arrayBuffer(), baseName);
      } else if (extension === "pdf") {
        const pdfjsLib = await loadPdfJs();
        const pdf = await pdfjsLib.getDocument({ data: await file.arrayBuffer() }).promise;
        images = await extractPdfImages(pdfjsLib, pdf, baseName);
      }
      if (images.length) {
        setExtractedImages((previous) => [
          ...previous,
          ...images.map((imageFile, index) => ({
            id: `${Date.now()}-${index}-${Math.random().toString(36).slice(2, 8)}`,
            file: imageFile,
            url: filePreviewUrl(imageFile),
            attachedTo: "",
          })),
        ]);
      }
    } catch {
      // Images are a bonus on top of the text import; a failure here shouldn't surface as an error.
    }

    event.target.value = "";
  };

  const attachExtractedImage = (imageId, targetValue) => {
    const image = extractedImages.find((item) => item.id === imageId);
    if (!image || !targetValue) return;
    if (targetValue.startsWith("group:")) {
      const groupKey = targetValue.slice("group:".length);
      const targetQuestion = questions.find((item) => item.groupKey === groupKey);
      if (!targetQuestion) return;
      updateQuestionGroup(targetQuestion.id, { imageFile: image.file, imagePreview: image.url });
    } else {
      updateQuestion(targetValue, { questionImageFile: image.file, questionImagePreview: image.url });
    }
    setExtractedImages((previous) =>
      previous.map((item) => (item.id === imageId ? { ...item, attachedTo: targetValue } : item))
    );
  };

  const removeExtractedImage = (imageId) => {
    setExtractedImages((previous) => previous.filter((item) => item.id !== imageId));
  };

  const updateQuestion = (questionId, patch) => {
    setQuestions((previous) => previous.map((item) => (item.id === questionId ? { ...item, ...patch } : item)));
  };

  const updateQuestionGroup = (questionId, patch) => {
    setQuestions((previous) =>
      previous.map((item) => {
        const source = previous.find((question) => question.id === questionId);
        if (!source?.groupKey || item.groupKey !== source.groupKey) {
          return item.id === questionId ? { ...item, group: { ...(item.group || {}), ...patch } } : item;
        }
        return { ...item, group: { ...(item.group || {}), ...patch } };
      })
    );
  };

  const attachQuestionToGroup = (questionId, groupKey) => {
    const source = questions.find((item) => item.groupKey === groupKey && item.id !== questionId);
    updateQuestion(questionId, {
      groupKey,
      group: source?.group || { title: "", group_type: "passage", passage_text: "", imagePreview: "" },
    });
  };

  /* Starts a comprehension: one new question already carrying its own passage
     group. Further questions join it by picking the group from their own
     "Passage / group" selector, and each keeps its own marks and its own type -
     objective in an objective or mixed exam, theory otherwise. */
  const addPassageQuestion = () => {
    const groupKey = `group-${Date.now()}`;
    const questionType = form.examFormat === "theory" ? "short_answer" : "mcq";
    addQuestion(questionType, {
      groupKey,
      group: { title: "", group_type: "comprehension", passage_text: "", imagePreview: "" },
    });
  };

  const createQuestionGroup = (questionId) => {
    updateQuestion(questionId, {
      groupKey: `group-${Date.now()}`,
      group: { title: "", group_type: "passage", passage_text: "", imagePreview: "" },
    });
  };

  const updateQuestionOption = (questionId, optionIndex, value) => {
    setQuestions((previous) =>
      previous.map((item) => {
        if (item.id !== questionId) return item;
        const options = [...(item.options || ["", "", "", ""])];
        options[optionIndex] = value;
        return { ...item, options };
      })
    );
  };

  const groupOptions = questions
    .filter((item) => item.groupKey)
    .reduce((options, item) => {
      if (!options.some((option) => option.key === item.groupKey)) {
        options.push({
          key: item.groupKey,
          label: item.group?.title || `${item.group?.group_type || "Passage"} group`,
        });
      }
      return options;
    }, []);

  const imageAssignTargets = [
    ...questions.map((item, index) => ({
      value: item.id,
      label: `Q${index + 1}${item.text ? `: ${String(item.text).slice(0, 40)}` : ""}`,
    })),
    ...groupOptions.map((group) => ({ value: `group:${group.key}`, label: `Passage: ${group.label}` })),
  ];

  return (
    <section className={`exam-builder-shell ${isEditing ? "exam-builder-editing" : ""}`}>
      <aside className="exam-builder-sidebar">
        <div className="exam-builder-brand">
          <div className="exam-builder-mark">E</div>
          <strong>Exam Builder</strong>
        </div>
        <nav aria-label="Exam builder sections">
          {builderSections.map(([key, label]) => (
            <button
              key={key}
              type="button"
              className={activeSection === key ? "active" : ""}
              onClick={() => setActiveSection(key)}
            >
              {label}
            </button>
          ))}
        </nav>
        <div className="exam-builder-user">
          <div className="avatar">{teacherName ? teacherName.slice(0, 2).toUpperCase() : "T"}</div>
          <div>
            <p>{teacherName || "Teacher"}</p>
            <span>Teacher</span>
          </div>
        </div>
      </aside>

      <main className="exam-builder-main">
        <div className="exam-builder-top">
          <div>
            <h2 id={isEditing ? "edit-exam-title" : undefined} role="heading" aria-level={1}>{isEditing ? "Edit exam" : "Build an exam"}</h2>
            <p>{isEditing ? form.title || "Untitled exam" : "Work through the five steps, save a draft whenever you like, then send it off when it's ready."}</p>
          </div>
          <div className="exam-builder-actions">
            {isEditing ? (
              <button type="button" className="table-action" onClick={onBackToList}>
                Back to my exams
              </button>
            ) : null}
            {isEditing && onStartNewExam ? (
              <button type="button" className="table-action" onClick={onStartNewExam}>
                Start a new exam
              </button>
            ) : null}
            <button type="button" className="table-action" onClick={() => setActiveSection("review")}>
              Preview
            </button>
            <span className={`cbt-status-pill tone-${isPublished ? "success" : "info"}`}>
              {isPublished ? "Published" : "Draft"}
            </span>
            <button type="button" onClick={handleSaveExam} disabled={saving}>
              {saving ? <><Spinner size={14} /> Saving…</> : "Save draft"}
            </button>
          </div>
        </div>

        {(feedback || error) ? (
          <div className={`form-feedback ${error ? "error" : "success"}`}>
            {error || feedback}
          </div>
        ) : null}

        <article className="exam-builder-card">
          <div className="exam-builder-tabs">
            {builderSections.map(([key, label]) => (
              <button
                key={key}
                type="button"
                className={activeSection === key ? "active" : ""}
                onClick={() => setActiveSection(key)}
              >
                {label}
              </button>
            ))}
          </div>

          {activeSection === "details" ? (
            <div className="exam-builder-form">
              <label className="panel-field">Exam title<input value={form.title} onChange={(event) => setField("title", event.target.value)} placeholder="e.g. Mathematics mid-term" /></label>
              <label className="panel-field">Exam code<input value={form.code} onChange={(event) => setField("code", event.target.value)} placeholder="Optional" /></label>
              <label className="panel-field full">Description<textarea value={form.description} onChange={(event) => setField("description", event.target.value)} rows={4} placeholder="A line or two about what this exam covers (optional)" /></label>
              <label className="panel-field full">
                Class / Course
                <MultiSelectBox
                  options={classOptions}
                  selected={form.classIds}
                  onChange={(ids) => setField("classIds", ids)}
                  emptyText="No classes found."
                />
                <small>
                  Leave none checked for "All classes". Check more than one to give each its own independent copy of this exam.
                </small>
              </label>
              <label className="panel-field">Subject<select value={form.subjectId} onChange={(event) => setField("subjectId", event.target.value)}><option value="">General</option>{subjectOptions.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
              <label className="panel-field">
                Exam type
                <select value={form.examFormat} onChange={(event) => setField("examFormat", event.target.value)}>
                  <option value="objective">Objective (MCQ)</option>
                  <option value="theory">Theory</option>
                  <option value="mixed">Mixed (Objective + Theory)</option>
                </select>
              </label>
              <label className="panel-field">Teacher<input value={teacherName || "Teacher"} readOnly /></label>
              <label className="panel-field">Opens<input type="datetime-local" value={form.startDate} onChange={(event) => setField("startDate", event.target.value)} /></label>
              <label className="panel-field">Closes<input type="datetime-local" value={form.endDate} onChange={(event) => setField("endDate", event.target.value)} /></label>
              <label className="panel-field">Time allowed (minutes)<input type="number" min="1" value={form.duration} onChange={(event) => setField("duration", event.target.value)} /></label>
              <label className="panel-field full">Instructions for students<textarea value={form.instructions} onChange={(event) => setField("instructions", event.target.value)} rows={6} /></label>
            </div>
          ) : null}

          {activeSection === "sections" ? (
            <div className="exam-builder-list">
              {sections.map((section, index) => (
                <div key={section.id} className="exam-builder-row">
                  <label className="panel-field">Section title<input value={section.title} onChange={(event) => setSections((previous) => previous.map((item) => item.id === section.id ? { ...item, title: event.target.value } : item))} /></label>
                  <label className="panel-field">Marks<input type="number" value={section.marks} onChange={(event) => setSections((previous) => previous.map((item) => item.id === section.id ? { ...item, marks: event.target.value } : item))} /></label>
                  <span>#{index + 1}</span>
                </div>
              ))}
              <button type="button" className="table-action" onClick={addSection}>+ Add a section</button>
            </div>
          ) : null}

          {activeSection === "questions" ? (
            <div className="exam-builder-list">
              {(() => {
                const importOptions = [];
                if (form.examFormat !== "theory") importOptions.push({ value: "bank", label: "My question bank" });
                if (form.examFormat !== "theory" && centralBoards.length) {
                  importOptions.push({ value: "central", label: "Central question bank (JAMB/WAEC/NECO)" });
                }
                if (form.examFormat === "objective") importOptions.push({ value: "paste", label: "Paste or upload questions" });
                if (!importOptions.length) return null;
                return (
                  <label className="panel-field full exam-builder-import-picker">
                    Add questions from
                    <select value={importSource} onChange={(event) => setImportSource(event.target.value)}>
                      <option value="">Write new questions below</option>
                      {importOptions.map((option) => (
                        <option key={option.value} value={option.value}>{option.label}</option>
                      ))}
                    </select>
                  </label>
                );
              })()}
              {importSource === "bank" && form.examFormat !== "theory" ? (
                <div className="cbt-bank-picker my-question-bank-picker">
                  <div className="cbt-bank-picker-head">
                    <div>
                      <h3>My question bank</h3>
                      <p>
                        Questions you've saved for reuse{form.subjectId ? " in this subject" : ""}
                        {form.classIds?.[0] ? ` and class` : ""} - and any a colleague has shared.
                      </p>
                    </div>
                  </div>
                  {myBankError ? <p className="form-feedback error">{myBankError}</p> : null}
                  {myBankLoading ? (
                    <p className="panel-empty compact"><Spinner size={12} /> Loading your bank...</p>
                  ) : myBankQuestions.length === 0 ? (
                    <p className="panel-empty compact">
                      Nothing saved yet - tick "Save to my question bank" on a question below to build one up.
                    </p>
                  ) : (
                    <ul className="my-question-bank-list">
                      {myBankQuestions.map((item) => {
                        const alreadyAdded = questions.some((question) => question.cbtBankQuestionId === item.id);
                        return (
                          <li key={item.id}>
                            <span className="my-question-bank-text">
                              {item.text}
                              {(item.subject_name || item.class_name) ? (
                                <small className="my-question-bank-meta">
                                  {[item.subject_name, item.class_name].filter(Boolean).join(" · ")}
                                </small>
                              ) : null}
                            </span>
                            <button
                              type="button"
                              className="table-action"
                              onClick={() => addFromMyBank(item)}
                              disabled={alreadyAdded}
                            >
                              {alreadyAdded ? "Added" : "Add"}
                            </button>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </div>
              ) : null}
              {importSource === "central" && form.examFormat !== "theory" && centralBoards.length ? (
                <div className="cbt-bank-picker">
                  <div className="cbt-bank-picker-head">
                    <div>
                      <h3>Central question bank</h3>
                      <p>Randomly import a set number of questions from a JAMB/WAEC/NECO topic.</p>
                    </div>
                  </div>
                  {centralError ? <p className="form-feedback error">{centralError}</p> : null}
                  <div className="exam-builder-row">
                    <label className="panel-field">
                      Board
                      <select value={centralBoard} onChange={(event) => setCentralBoard(event.target.value)}>
                        <option value="">Select board</option>
                        {centralBoards.map((board) => (
                          <option key={board} value={board}>{board}</option>
                        ))}
                      </select>
                    </label>
                    <label className="panel-field">
                      Subject
                      <select value={centralSubject} onChange={(event) => setCentralSubject(event.target.value)} disabled={!centralBoard}>
                        <option value="">Select subject</option>
                        {centralSubjects.map((subject) => (
                          <option key={subject} value={subject}>{subject}</option>
                        ))}
                      </select>
                    </label>
                    <label className="panel-field">
                      Topic
                      <select value={centralTopicId} onChange={(event) => setCentralTopicId(event.target.value)} disabled={!centralSubject}>
                        <option value="">Select topic</option>
                        {centralTopics.map((topic) => (
                          <option key={topic.id} value={topic.id}>{topic.name}</option>
                        ))}
                      </select>
                    </label>
                    <label className="panel-field">
                      Number of questions
                      <input
                        type="number"
                        min="1"
                        value={centralCount}
                        onChange={(event) => setCentralCount(event.target.value)}
                        disabled={!centralTopicId}
                      />
                    </label>
                  </div>
                  <div className="table-actions-inline">
                    <button
                      type="button"
                      className="table-action active"
                      onClick={handleCentralImport}
                      disabled={!centralTopicId || centralImporting}
                    >
                      {centralImporting ? <><Spinner size={12} /> Importing...</> : "Import questions"}
                    </button>
                  </div>
                </div>
              ) : null}
              {importSource === "paste" && form.examFormat === "objective" ? (
                <div className="standard-question-import">
                  <div className="cbt-bank-picker-head">
                    <div>
                      <h3>Import standard questions</h3>
                      <p>Teachers and admins can paste or upload MCQs from common school question formats.</p>
                    </div>
                    <div className="table-actions-inline">
                      <label className="table-action file-action">
                        Choose file
                        <input type="file" accept=".csv,.tsv,.txt,.tdx,.json,.qti,.xml,.docx,.pdf" onChange={handleImportFile} />
                      </label>
                      <button type="button" className="table-action active" onClick={importStandardQuestions}>
                        Import questions
                      </button>
                    </div>
                  </div>
                  <textarea
                    className="standard-import-textarea"
                    value={importText}
                    onChange={(event) => {
                      setImportText(event.target.value);
                      setImportError("");
                      setImportFeedback("");
                    }}
                    placeholder={IMPORT_SAMPLE}
                    rows={8}
                  />
                  {importError ? <p className="form-feedback error">{importError}</p> : null}
                  {importFeedback ? <p className="form-feedback success">{importFeedback}</p> : null}
                  {extractedImages.length ? (
                    <div className="extracted-images-panel">
                      <div className="cbt-bank-picker-head">
                        <div>
                          <h4>Images found in the file</h4>
                          <p>Pick which question (or passage) each image belongs to. Nothing is attached automatically.</p>
                        </div>
                        <button type="button" className="table-action" onClick={() => setExtractedImages([])}>
                          Clear all
                        </button>
                      </div>
                      <div className="extracted-images-grid">
                        {extractedImages.map((image) => (
                          <div key={image.id} className="extracted-image-card">
                            <img src={image.url} alt="Extracted from imported file" />
                            <select
                              value={image.attachedTo || ""}
                              onChange={(event) => attachExtractedImage(image.id, event.target.value)}
                            >
                              <option value="">Attach to...</option>
                              {imageAssignTargets.map((target) => (
                                <option key={target.value} value={target.value}>{target.label}</option>
                              ))}
                            </select>
                            {image.attachedTo ? <small className="field-note">Attached &#10003;</small> : null}
                            <button type="button" className="table-action" onClick={() => removeExtractedImage(image.id)}>
                              Remove
                            </button>
                          </div>
                        ))}
                      </div>
                    </div>
                  ) : null}
                </div>
              ) : null}
              {questions.map((question, index) => {
                const questionType = question.questionType || "mcq";
                const isTheoryQuestion = THEORY_QUESTION_TYPES.has(questionType);
                const isComposition = isCompositionQuestion(question);
                const isExpanded = expandedQuestionId === question.id;
                const correctOptionLabel = !isTheoryQuestion && question.options?.length
                  ? String.fromCharCode(65 + Number(question.correctIndex))
                  : "";
                return (
                <div key={question.id} className={`exam-builder-question${isExpanded ? " is-expanded" : " is-collapsed"}`}>
                  {question.sourceLabel ? <div className="cbt-question-source">From {question.sourceLabel}</div> : null}
                  <div className="exam-builder-row question-reorder-row">
                    <button
                      type="button"
                      className={`exam-question-toggle${isExpanded ? " is-open" : ""}`}
                      onClick={() => toggleQuestionExpanded(question.id)}
                      aria-expanded={isExpanded}
                    >
                      <span className="exam-question-chevron">▾</span>
                      <span className="question-index">
                        Question {index + 1}
                        <small className="question-index-kind">
                          {isComposition ? "Composition" : QUESTION_TYPE_LABELS[questionType] || questionType}
                          {question.groupKey ? " · in passage" : ""}
                        </small>
                      </span>
                      {!isExpanded ? (
                        <span className="exam-question-summary">
                          {question.text ? <span className="exam-question-summary-text">{questionTextPreview(question.text)}</span> : null}
                          <span className="exam-question-summary-meta">
                            {questionMarkValue(question)} mark{questionMarkValue(question) === 1 ? "" : "s"}
                            {correctOptionLabel ? ` · Correct: ${correctOptionLabel}` : ""}
                          </span>
                        </span>
                      ) : null}
                    </button>
                    <div className="table-actions-inline exam-question-header-actions">
                      <button
                        type="button"
                        className="exam-question-icon-action"
                        onClick={() => moveQuestion(question.id, -1)}
                        disabled={index === 0}
                        aria-label={`Move question ${index + 1} up`}
                        title="Move up"
                      >
                        &uarr;
                      </button>
                      <button
                        type="button"
                        className="exam-question-icon-action"
                        onClick={() => moveQuestion(question.id, 1)}
                        disabled={index === questions.length - 1}
                        aria-label={`Move question ${index + 1} down`}
                        title="Move down"
                      >
                        &darr;
                      </button>
                      <button
                        type="button"
                        className="table-action"
                        onClick={() => duplicateQuestion(question.id)}
                        aria-label={`Duplicate question ${index + 1}`}
                        title="Duplicate this question"
                      >
                        Duplicate
                      </button>
                      <button
                        type="button"
                        className="table-action danger"
                        onClick={() => setPendingRemoval({ id: question.id, number: index + 1, marks: questionMarkValue(question) })}
                        aria-label={`Remove question ${index + 1}`}
                      >
                        Remove
                      </button>
                    </div>
                  </div>
                  <div className={`exam-question-body${isExpanded ? " is-expanded" : ""}`}>
                  <div className="exam-builder-row">
                    <label className="panel-field full">
                      {isComposition ? "Composition topic / instructions" : "Question text"}
                      <FormattedTextarea
                        value={question.text}
                        onChange={(event) => updateQuestion(question.id, { text: event.target.value })}
                        rows={isComposition ? 6 : 3}
                      />
                    </label>
                    {form.examFormat === "mixed" ? (
                      <label className="panel-field">
                        Type
                        <select
                          value={isComposition ? COMPOSITION_KIND : questionType}
                          onChange={(event) => {
                            const choice = event.target.value;
                            const nextType = choice === COMPOSITION_KIND ? "essay" : choice;
                            updateQuestion(question.id, {
                              questionType: nextType,
                              kind: choice === COMPOSITION_KIND ? COMPOSITION_KIND : "",
                              options: THEORY_QUESTION_TYPES.has(nextType) ? question.options : (question.options?.length ? question.options : ["", "", "", ""]),
                            });
                          }}
                        >
                          <option value="mcq">Objective (MCQ)</option>
                          <option value="short_answer">Theory - Short Answer</option>
                          <option value="paragraph">Theory - Paragraph</option>
                          <option value="essay">Theory - Essay</option>
                          <option value={COMPOSITION_KIND}>Composition</option>
                        </select>
                      </label>
                    ) : form.examFormat === "theory" ? (
                      <label className="panel-field">
                        Answer space
                        <select
                          value={isComposition ? COMPOSITION_KIND : questionType}
                          onChange={(event) => {
                            const choice = event.target.value;
                            updateQuestion(question.id, {
                              questionType: choice === COMPOSITION_KIND ? "essay" : choice,
                              kind: choice === COMPOSITION_KIND ? COMPOSITION_KIND : "",
                            });
                          }}
                        >
                          <option value="short_answer">Short Answer</option>
                          <option value="paragraph">Paragraph</option>
                          <option value="essay">Essay</option>
                          <option value={COMPOSITION_KIND}>Composition</option>
                        </select>
                      </label>
                    ) : (
                      <label className="panel-field">Type<input value="Objective MCQ" readOnly /></label>
                    )}
                    <label className="panel-field">Marks<input type="number" min="1" value={question.marks} onChange={(event) => updateQuestion(question.id, { marks: event.target.value })} /></label>
                  </div>
                  {!isTheoryQuestion ? (
                    <div className="exam-option-list">
                      <p className="exam-option-list-label">Answer options &middot; select the correct answer</p>
                      {(question.options || []).map((option, optionIndex) => {
                        const letter = String.fromCharCode(65 + optionIndex);
                        const isCorrect = Number(question.correctIndex) === optionIndex;
                        return (
                          <div key={optionIndex} className={`exam-option-row${isCorrect ? " is-correct" : ""}`}>
                            <span className="exam-option-letter">{letter}</span>
                            <input
                              className="exam-option-input"
                              value={option}
                              onChange={(event) => updateQuestionOption(question.id, optionIndex, event.target.value)}
                              placeholder={`Answer option ${letter}`}
                            />
                            <button
                              type="button"
                              className={`exam-option-radio${isCorrect ? " is-selected" : ""}`}
                              onClick={() => updateQuestion(question.id, { correctIndex: optionIndex })}
                              aria-pressed={isCorrect}
                              aria-label={`Mark option ${letter} as the correct answer`}
                              title="Correct answer"
                            />
                            <button
                              type="button"
                              className="exam-option-remove"
                              onClick={() => removeOption(question.id, optionIndex)}
                              disabled={(question.options || []).length <= MIN_MCQ_OPTIONS}
                              aria-label={`Remove option ${letter}`}
                              title="Remove this option"
                            >
                              &times;
                            </button>
                          </div>
                        );
                      })}
                      <button type="button" className="exam-option-add" onClick={() => addOption(question.id)}>
                        + Add option
                      </button>
                    </div>
                  ) : null}
                  <details className="exam-question-more">
                    <summary>More options</summary>
                    <div className="exam-builder-row question-media-row">
                      <label className="panel-field">
                        Question image
                        <input
                          type="file"
                          accept="image/*"
                          onChange={(event) => {
                            const file = event.target.files?.[0] || null;
                            updateQuestion(question.id, {
                              questionImageFile: file,
                              questionImagePreview: file ? filePreviewUrl(file) : question.questionImagePreview || "",
                            });
                          }}
                        />
                      </label>
                      {question.questionImagePreview ? (
                        <img className="question-builder-image-preview" src={question.questionImagePreview} alt="Question attachment preview" />
                      ) : null}
                      {isTheoryQuestion ? (
                        <label className="panel-field">
                          File attachment (optional)
                          <input
                            type="file"
                            onChange={(event) => {
                              const file = event.target.files?.[0] || null;
                              updateQuestion(question.id, {
                                questionAttachmentFile: file,
                                questionAttachmentName: file ? file.name : question.questionAttachmentName || "",
                              });
                            }}
                          />
                          {question.questionAttachmentName ? <small>{question.questionAttachmentName}</small> : null}
                        </label>
                      ) : null}
                    </div>
                    <div className="question-group-builder">
                      <div className="exam-builder-row">
                        <label className="panel-field">
                          Passage / group
                          <select
                            value={question.groupKey || ""}
                            onChange={(event) => {
                              const nextKey = event.target.value;
                              if (!nextKey) updateQuestion(question.id, { groupKey: "", group: { title: "", group_type: "passage", passage_text: "", imagePreview: "" } });
                              else attachQuestionToGroup(question.id, nextKey);
                            }}
                          >
                            <option value="">Standalone question</option>
                            {groupOptions.map((group) => (
                              <option key={group.key} value={group.key}>{group.label}</option>
                            ))}
                          </select>
                        </label>
                        <button type="button" className="table-action" onClick={() => createQuestionGroup(question.id)}>
                          New passage group
                        </button>
                      </div>
                      {question.groupKey ? (
                        <>
                          <div className="exam-builder-row">
                            <label className="panel-field">
                              Group type
                              <select value={question.group?.group_type || "passage"} onChange={(event) => updateQuestionGroup(question.id, { group_type: event.target.value })}>
                                <option value="passage">Passage</option>
                                <option value="comprehension">Comprehension</option>
                                <option value="register">Register</option>
                                <option value="diagram">Diagram / chart</option>
                                <option value="other">Other</option>
                              </select>
                            </label>
                            <label className="panel-field full">
                              Group title
                              <input value={question.group?.title || ""} onChange={(event) => updateQuestionGroup(question.id, { title: event.target.value })} placeholder="e.g. Passage A" />
                            </label>
                          </div>
                          <label className="panel-field full">
                            Passage / shared prompt
                            <FormattedTextarea
                              value={question.group?.passage_text || ""}
                              onChange={(event) => updateQuestionGroup(question.id, { passage_text: event.target.value })}
                              rows={4}
                              placeholder="Text shown once before all linked questions"
                            />
                          </label>
                          <div className="exam-builder-row question-media-row">
                            <label className="panel-field">
                              Passage image
                              <input
                                type="file"
                                accept="image/*"
                                onChange={(event) => {
                                  const file = event.target.files?.[0] || null;
                                  updateQuestionGroup(question.id, {
                                    imageFile: file,
                                    imagePreview: file ? filePreviewUrl(file) : question.group?.imagePreview || "",
                                  });
                                }}
                              />
                            </label>
                            {question.group?.imagePreview ? (
                              <img className="question-builder-image-preview" src={question.group.imagePreview} alt="Passage attachment preview" />
                            ) : null}
                          </div>
                        </>
                      ) : null}
                    </div>
                    {!isTheoryQuestion ? (
                      <>
                        <div className="exam-builder-row">
                          <label className="panel-field full">
                            Teacher note / explanation
                            <FormattedTextarea
                              value={question.explanation}
                              onChange={(event) => updateQuestion(question.id, { explanation: event.target.value })}
                              rows={2}
                              placeholder="Optional review note for teacher records"
                            />
                          </label>
                        </div>
                        {!question.cbtBankQuestionId ? (
                          <label className="panel-field full checkbox-field">
                            <input
                              type="checkbox"
                              checked={Boolean(question.saveToBank)}
                              onChange={(event) => updateQuestion(question.id, { saveToBank: event.target.checked })}
                            />
                            Save to my question bank, so I can reuse it in a future exam
                          </label>
                        ) : null}
                      </>
                    ) : (
                      <div className="exam-builder-row">
                        <label className="panel-field full">
                          Model answer / grading notes (optional, for the grader only - students never see this)
                          <FormattedTextarea
                            value={question.explanation}
                            onChange={(event) => updateQuestion(question.id, { explanation: event.target.value })}
                            rows={3}
                            placeholder="Optional notes to guide manual grading"
                          />
                        </label>
                      </div>
                    )}
                  </details>
                  </div>
                </div>
                );
              })}
              <div className="exam-builder-add-row">
                <div className="exam-add-question-trigger" title="Add a question">
                  <span className="exam-add-question-icon" aria-hidden="true">+</span>
                  <select
                    value=""
                    aria-label="Add a question"
                    onChange={(event) => {
                      const value = event.target.value;
                      if (value === "mcq") addQuestion("mcq");
                      else if (value === "theory") addQuestion("short_answer");
                      else if (value === "composition") addQuestion("essay", { kind: COMPOSITION_KIND, marks: "20" });
                      // A passage question is an ordinary question with a group
                      // attached; the group carries the passage, and further
                      // questions join it from the "Passage / group" picker on
                      // each question.
                      else if (value === "passage") addPassageQuestion();
                    }}
                  >
                    <option value="" disabled>Add a question</option>
                    {form.examFormat !== "theory" ? (
                      <option value="mcq">{form.examFormat === "mixed" ? "Objective question" : "Add a question"}</option>
                    ) : null}
                    {form.examFormat !== "objective" ? <option value="theory">Theory question</option> : null}
                    {form.examFormat !== "objective" ? <option value="composition">Composition</option> : null}
                    <option value="passage">Passage / comprehension</option>
                  </select>
                </div>
              </div>
              <p className="exam-builder-total">
                {questions.length} question{questions.length === 1 ? "" : "s"} &bull; {totalMarks} mark{totalMarks === 1 ? "" : "s"} in all
              </p>
            </div>
          ) : null}

          {activeSection === "settings" ? (
            <div className="exam-builder-settings">
              <label className="remember-row"><input type="checkbox" checked={form.randomizeQuestions} onChange={(event) => setField("randomizeQuestions", event.target.checked)} /> Shuffle the questions for each student</label>
              <label className="remember-row"><input type="checkbox" checked={form.showResults} disabled /> Only share results with you after a student submits</label>
              <p className="student-panel-sub">
                This exam is currently <strong>{isPublished ? "published" : "a draft"}</strong>.{" "}
                {canPublishExam
                  ? "Save draft only keeps your changes. Use Publish exam at the bottom when you're ready to open it to students."
                  : "Save draft only keeps your changes. Use Send to admin at the bottom when you're ready for an administrator to review and publish it."}
              </p>
            </div>
          ) : null}

          {activeSection === "review" ? (
            <div className="exam-review-grid">
              <MetricCard label="Exam" value={form.title || "Untitled"} trend={form.code || "No code yet"} />
              <MetricCard label="Class" value={selectedClassLabels.length ? selectedClassLabels.join(", ") : "All classes"} trend={selectedSubject?.name || "General"} />
              <MetricCard label="Duration" value={`${manualDuration || 0} mins`} trend={`${form.startDate || "-"} to ${form.endDate || "-"}`} />
              <MetricCard label="Questions" value={questions.length} trend={`${totalMarks} total marks`} />
              <article className="app-panel full">
                <h3>Instructions</h3>
                <RichText className="message-body" value={form.instructions} placeholder={<em>(No instructions)</em>} />
              </article>
              <article className="app-panel full">
                <h3>Student preview</h3>
                <p>This is exactly what a student will see: the options for objective questions, or an empty answer box for theory.</p>
                {questions.map((question, index) => {
                  const questionType = question.questionType || "mcq";
                  const isTheory = THEORY_QUESTION_TYPES.has(questionType);
                  const isComposition = isCompositionQuestion(question);
                  // A passage is printed once, above the first question that uses
                  // it, rather than repeated under every question in the group.
                  const groupKey = question.groupKey || "";
                  const isFirstOfGroup = Boolean(groupKey)
                    && questions.findIndex((item) => item.groupKey === groupKey) === index;
                  return (
                    <div key={question.id} className="exam-preview-question">
                      {isFirstOfGroup ? (
                        <div className="exam-preview-passage">
                          {question.group?.title ? <h4>{question.group.title}</h4> : null}
                          <RichText value={question.group?.passage_text} placeholder={<em>(Empty passage)</em>} />
                        </div>
                      ) : null}
                      <p className="exam-preview-question-text">
                        <strong>Q{index + 1}.</strong>{" "}
                        <small className="exam-preview-kind">
                          {isComposition ? "Composition" : QUESTION_TYPE_LABELS[questionType] || questionType}
                        </small>{" "}
                        <small>({questionMarkValue(question) || 1} mark{questionMarkValue(question) === 1 ? "" : "s"})</small>
                      </p>
                      {/* Rendered, not escaped - this is the editor's own HTML, so
                          showing it as text is what put raw <br> and <strong> on
                          screen in the first place. */}
                      <RichText className="exam-preview-question-body" value={question.text} placeholder={<em>(Empty question text)</em>} />
                      {isTheory ? (
                        <textarea
                          className="theory-answer-box"
                          rows={isComposition ? 8 : 3}
                          placeholder={isComposition ? "Student composition space" : "Student answer space"}
                          disabled
                        />
                      ) : (
                        <div className="exam-preview-options">
                          {(question.options || []).map((option, optionIndex) => (
                            <label key={optionIndex} className="option-label">
                              <input type="radio" disabled />
                              <span>
                                {String.fromCharCode(65 + optionIndex)}.{" "}
                                <RichText as="span" value={option} placeholder={<em>(empty option)</em>} />
                              </span>
                            </label>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })}
              </article>
            </div>
          ) : null}
        </article>

        <div className="exam-builder-bottom-actions">
          <p>
            {isPublished
              ? "This exam is live. Publishing again re-confirms it with your latest changes."
              : canPublishExam
                ? "Happy with it? Publish the exam to open it to eligible students."
                : "Happy with it? Send the exam to your administrator to review and publish."}
          </p>
          <button type="button" className="btn-primary exam-builder-publish-btn" onClick={handlePublishExam} disabled={saving || publishing}>
            {publishing ? <><Spinner size={14} /> {canPublishExam ? "Publishing…" : "Sending…"}</> : canPublishExam ? "Publish exam" : "Send to admin"}
          </button>
        </div>
      </main>

      {pendingPublish ? (
        <div
          className="modal-overlay"
          role="dialog"
          aria-modal="true"
          aria-labelledby="publish-exam-title"
          onClick={(event) => { if (event.target === event.currentTarget) setPendingPublish(false); }}
        >
          <article className="app-panel edit-modal-card" style={{ maxWidth: "28rem" }}>
            <div className="edit-modal-head">
              <div>
                <h3 id="publish-exam-title">{canPublishExam ? "Publish this exam?" : "Send this exam to your admin?"}</h3>
                <p>
                  {canPublishExam
                    ? "Once published, eligible students will be able to access it with just their Student ID."
                    : "Your admin will be notified to review and publish this exam. It stays a draft until they do."}
                </p>
              </div>
              <button type="button" className="edit-modal-close" onClick={() => setPendingPublish(false)} aria-label="Close">×</button>
            </div>
            {canPublishExam && isNonK12School ? (
              <ExamInterfaceStylePicker value={interfaceStyle} onChange={setInterfaceStyle} />
            ) : null}
            <div className="panel-form-actions">
              <button type="button" onClick={confirmPublishExam} disabled={publishing}>
                {publishing ? <><Spinner size={14} /> {canPublishExam ? "Publishing..." : "Sending..."}</> : canPublishExam ? "Publish Exam" : "Send to Admin"}
              </button>
              <button type="button" className="btn-secondary" onClick={() => setPendingPublish(false)} disabled={publishing}>Cancel</button>
            </div>
          </article>
        </div>
      ) : null}

      {pendingRemoval ? (
        <div
          className="modal-overlay"
          role="dialog"
          aria-modal="true"
          aria-labelledby="remove-question-title"
          onClick={(event) => { if (event.target === event.currentTarget) setPendingRemoval(null); }}
        >
          <article className="app-panel edit-modal-card" style={{ maxWidth: "28rem" }}>
            <div className="edit-modal-head">
              <div>
                <h3 id="remove-question-title">Remove question {pendingRemoval.number}?</h3>
                <p>
                  The questions after it are renumbered, and {pendingRemoval.marks} mark
                  {pendingRemoval.marks === 1 ? "" : "s"} come off the total. Nothing is
                  removed from the saved exam until you save.
                </p>
              </div>
              <button type="button" className="edit-modal-close" onClick={() => setPendingRemoval(null)} aria-label="Close">×</button>
            </div>
            <div className="panel-form-actions">
              <button type="button" className="table-action danger" onClick={() => removeQuestion(pendingRemoval.id)}>
                Remove question
              </button>
              <button type="button" className="btn-secondary" onClick={() => setPendingRemoval(null)}>Cancel</button>
            </div>
          </article>
        </div>
      ) : null}
    </section>
  );
}

const defaultQuestionTypeForFormat = (examFormat) => (examFormat === "theory" ? "short_answer" : "mcq");

const normalizeGroupBankQuestion = (item) => {
  const options = [...(item.options || [])];
  while (options.length < 4) options.push("");
  const correctIndex = Math.max(0, options.findIndex((option) => option === item.correct_answer));
  return {
    id: `bank-${item.id}-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
    cbtBankQuestionId: item.id,
    sourceLabel: item.bank_name || "CBT question bank",
    questionType: "mcq",
    text: item.text || "",
    marks: String(item.points || 1),
    options,
    correctIndex,
    explanation: item.explanation || "",
    groupKey: "",
    group: { title: "", group_type: "passage", passage_text: "", imagePreview: "" },
  };
};

// Compact per-subject board -> subject -> topic -> count picker, mirroring
// TeacherExamBuilder's own central-bank import (same three endpoints), just
// scoped to whichever subject row it's mounted under.
function ExamGroupBankPicker({ session, existingBankIds, onImport }) {
  const [boards, setBoards] = useState([]);
  const [board, setBoard] = useState("");
  const [subjects, setSubjects] = useState([]);
  const [subject, setSubject] = useState("");
  const [topics, setTopics] = useState([]);
  const [topicId, setTopicId] = useState("");
  const [count, setCount] = useState("10");
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!session) return;
    (async () => {
      try {
        const result = await requestJson(session, "GET", "/api/app/exams/question-bank/sections/");
        setBoards(result.boards || []);
      } catch {
        setBoards([]);
      }
    })();
  }, [session]);

  useEffect(() => {
    setSubject("");
    setSubjects([]);
    setTopicId("");
    setTopics([]);
    if (!session || !board) return;
    (async () => {
      try {
        const result = await requestJson(session, "GET", `/api/app/exams/question-bank/sections/subjects/?board=${encodeURIComponent(board)}`);
        setSubjects(result.subjects || []);
      } catch (loadError) {
        setError(loadError.message || "Could not load subjects for that board.");
      }
    })();
  }, [session, board]);

  useEffect(() => {
    setTopicId("");
    setTopics([]);
    if (!session || !board || !subject) return;
    (async () => {
      try {
        const params = new URLSearchParams({ board, subject });
        const result = await requestJson(session, "GET", `/api/app/exams/question-bank/sections/topics/?${params.toString()}`);
        setTopics(result.topics || []);
      } catch (loadError) {
        setError(loadError.message || "Could not load topics for that subject.");
      }
    })();
  }, [session, board, subject]);

  if (!boards.length) return null;

  const handleImport = async () => {
    const numericCount = Number(count);
    if (!board || !subject || !topicId) {
      setError("Select a board, subject, and topic first.");
      return;
    }
    if (!Number.isInteger(numericCount) || numericCount < 1) {
      setError("Enter how many questions you want.");
      return;
    }
    setError("");
    setImporting(true);
    try {
      const result = await requestJson(session, "POST", "/api/app/exams/question-bank/import/", {
        board,
        subject,
        topic_id: topicId,
        count: numericCount,
        exclude_ids: existingBankIds,
      });
      onImport((result.questions || []).map(normalizeGroupBankQuestion));
    } catch (importError) {
      setError(importError.message || "Could not import questions from the central bank.");
    } finally {
      setImporting(false);
    }
  };

  return (
    <div className="app-panel eg-bank-picker">
      <h4>Import from Question Bank</h4>
      <div className="panel-form-grid">
        <label className="panel-field">
          Board
          <select value={board} onChange={(event) => setBoard(event.target.value)}>
            <option value="">Select board</option>
            {boards.map((item) => <option key={item} value={item}>{item}</option>)}
          </select>
        </label>
        <label className="panel-field">
          Subject
          <select value={subject} onChange={(event) => setSubject(event.target.value)} disabled={!board}>
            <option value="">Select subject</option>
            {subjects.map((item) => <option key={item} value={item}>{item}</option>)}
          </select>
        </label>
        <label className="panel-field">
          Topic
          <select value={topicId} onChange={(event) => setTopicId(event.target.value)} disabled={!subject}>
            <option value="">Select topic</option>
            {topics.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </label>
        <label className="panel-field">
          Number of questions
          <input type="number" min="1" value={count} onChange={(event) => setCount(event.target.value)} />
        </label>
      </div>
      <button type="button" className="btn-secondary" onClick={handleImport} disabled={importing}>
        {importing ? <><Spinner /> Importing...</> : "Import questions"}
      </button>
      {error ? <p className="form-feedback error">{error}</p> : null}
    </div>
  );
}

function ExamGroupQuestionRow({ question, index, examFormat, onUpdate, onRemove }) {
  const isTheory = THEORY_QUESTION_TYPES.has(question.questionType);
  const [expanded, setExpanded] = useState(true);
  const preview = questionTextPreview(question.text);

  return (
    <div className="app-panel eg-question-row">
      <button type="button" className={`exam-question-toggle${expanded ? " is-open" : ""}`} onClick={() => setExpanded((prev) => !prev)}>
        <span className="exam-question-chevron">▾</span>
        <strong>{`Question ${index + 1}`}</strong>
        {question.sourceLabel ? <span> — from {question.sourceLabel}</span> : null}
        {!expanded && preview ? <span className="exam-question-summary">{preview}</span> : null}
      </button>
      {expanded ? (
        <>
          <div className="panel-form-grid">
            {examFormat === "mixed" ? (
              <label className="panel-field">
                Type
                <select value={question.questionType} onChange={(event) => onUpdate({ questionType: event.target.value, correctIndex: 0 })}>
                  {Object.entries(QUESTION_TYPE_LABELS).map(([type, label]) => <option key={type} value={type}>{label}</option>)}
                </select>
              </label>
            ) : null}
            <label className="panel-field full">
              {`Question ${index + 1}`}
              <textarea value={question.text} onChange={(event) => onUpdate({ text: event.target.value })} rows={2} />
            </label>
            {!isTheory ? (
              <>
                {[0, 1, 2, 3].map((optionIndex) => (
                  <label className="panel-field" key={optionIndex}>
                    {`Option ${String.fromCharCode(65 + optionIndex)}`}
                    <input
                      value={question.options[optionIndex] || ""}
                      onChange={(event) => {
                        const options = [...question.options];
                        options[optionIndex] = event.target.value;
                        onUpdate({ options });
                      }}
                    />
                  </label>
                ))}
                <label className="panel-field">
                  Correct Answer
                  <select value={question.correctIndex} onChange={(event) => onUpdate({ correctIndex: Number(event.target.value) })}>
                    {question.options.map((option, optionIndex) => (
                      <option key={optionIndex} value={optionIndex}>{option || `Option ${String.fromCharCode(65 + optionIndex)}`}</option>
                    ))}
                  </select>
                </label>
              </>
            ) : null}
            <label className="panel-field">
              Marks
              <input type="number" min="1" value={question.marks} onChange={(event) => onUpdate({ marks: event.target.value })} />
            </label>
          </div>
          <button type="button" className="table-action danger" onClick={onRemove}>Remove question</button>
        </>
      ) : null}
    </div>
  );
}

const EXAM_INTERFACE_STYLE_OPTIONS = [
  {
    value: "classic",
    label: "SchoolDom Classic",
    description: "The familiar SchoolDom exam screen students already use.",
  },
  {
    value: "jamb",
    label: "JAMB-style",
    description: "One shared timer with a subject tab bar to switch between subjects, matching the real JAMB UTME screen.",
  },
  {
    value: "waec",
    label: "WAEC-style",
    description: "One subject at a time with a Mark for Review sidebar, matching the real WAEC CBT screen.",
  },
];

// Shown to a Non K-12 admin right before they publish an exam or exam group -
// lets them pick which student-facing CBT interface to simulate. See
// Exam.interface_style/ExamGroup.interface_style.
function ExamInterfaceStylePicker({ value, onChange }) {
  return (
    <div className="exam-interface-style-picker">
      <p className="exam-interface-style-picker-label">Student interface for this exam</p>
      <div className="exam-interface-style-options">
        {EXAM_INTERFACE_STYLE_OPTIONS.map((option) => (
          <label
            key={option.value}
            className={`exam-interface-style-option${value === option.value ? " selected" : ""}`}
          >
            <input
              type="radio"
              name="exam-interface-style"
              value={option.value}
              checked={value === option.value}
              onChange={() => onChange(option.value)}
            />
            <span className={`exam-interface-style-preview exam-interface-style-preview-${option.value}`} aria-hidden="true" />
            <span className="exam-interface-style-option-text">
              <strong>{option.label}</strong>
              <small>{option.description}</small>
            </span>
          </label>
        ))}
      </div>
      {value !== "classic" ? (
        <p className="exam-interface-style-disclaimer">
          Simulation only — not affiliated with or endorsed by WAEC or JAMB.
        </p>
      ) : null}
    </div>
  );
}

function ExamGroupDocumentImport({ onImport }) {
  const [importText, setImportText] = useState("");
  const [importError, setImportError] = useState("");
  const [importFeedback, setImportFeedback] = useState("");

  const handleImportFile = async (event) => {
    const file = event.target.files?.[0];
    if (!file) return;
    try {
      const text = await readImportFileText(file);
      setImportText(text);
      setImportError("");
      setImportFeedback(`${file.name} converted to editable text. Review it, then import.`);
    } catch (fileError) {
      setImportFeedback("");
      setImportError(fileError.message || "Could not read the selected file.");
    }
    event.target.value = "";
  };

  const importQuestions = () => {
    setImportError("");
    setImportFeedback("");
    try {
      const importedQuestions = parseImportedQuestions(importText);
      onImport(importedQuestions);
      setImportText("");
      setImportFeedback(`${importedQuestions.length} question${importedQuestions.length === 1 ? "" : "s"} imported.`);
    } catch (importParseError) {
      setImportError(importParseError.message || "Could not import questions.");
    }
  };

  return (
    <div className="standard-question-import">
      <div className="cbt-bank-picker-head">
        <div>
          <h4>Paste or upload questions</h4>
          <p>Import MCQs from a document (DOCX, PDF, CSV, TXT) or paste them in, the same way you would for a normal exam.</p>
        </div>
        <div className="table-actions-inline">
          <label className="table-action file-action">
            Choose file
            <input type="file" accept=".csv,.tsv,.txt,.tdx,.json,.qti,.xml,.docx,.pdf" onChange={handleImportFile} />
          </label>
          <button type="button" className="table-action active" onClick={importQuestions}>
            Import questions
          </button>
        </div>
      </div>
      <textarea
        className="standard-import-textarea"
        value={importText}
        onChange={(event) => {
          setImportText(event.target.value);
          setImportError("");
          setImportFeedback("");
        }}
        placeholder={IMPORT_SAMPLE}
        rows={8}
      />
      {importError ? <p className="form-feedback error">{importError}</p> : null}
      {importFeedback ? <p className="form-feedback success">{importFeedback}</p> : null}
    </div>
  );
}

function ExamGroupSubjectPanel({ session, row, subjectOptions, timingMode, onUpdateRow, onRemoveRow, canRemove }) {
  const updateQuestion = (questionId, patch) => {
    onUpdateRow(row.rowId, {
      questions: row.questions.map((item) => (item.id === questionId ? { ...item, ...patch } : item)),
    });
  };
  const addQuestion = () => {
    onUpdateRow(row.rowId, {
      questions: [...row.questions, { ...newBuilderQuestion(defaultQuestionTypeForFormat(row.examFormat)) }],
    });
  };
  const removeQuestion = (questionId) => {
    onUpdateRow(row.rowId, { questions: row.questions.filter((item) => item.id !== questionId) });
  };
  const existingBankIds = row.questions.map((item) => item.cbtBankQuestionId).filter(Boolean);
  const addFromImport = (importedQuestions) => {
    onUpdateRow(row.rowId, {
      questions: row.questions.length === 1 && isBlankBuilderQuestion(row.questions[0])
        ? importedQuestions
        : [...row.questions, ...importedQuestions],
    });
  };

  return (
    <article className="app-panel eg-subject-panel">
      <div className="panel-form-grid">
        <label className="panel-field">
          Subject
          <select value={row.subjectId} onChange={(event) => onUpdateRow(row.rowId, { subjectId: event.target.value })}>
            <option value="">Select subject</option>
            {subjectOptions.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        </label>
        <label className="panel-field">
          Format
          <select
            value={row.examFormat}
            onChange={(event) => onUpdateRow(row.rowId, { examFormat: event.target.value })}
          >
            <option value="objective">Objective (MCQ)</option>
            <option value="theory">Theory</option>
            <option value="mixed">Mixed (Objective + Theory)</option>
          </select>
        </label>
        {timingMode === ExamGroupBuilder.TIMING_PER_SUBJECT ? (
          <label className="panel-field">
            Duration (minutes)
            <input type="number" min="1" value={row.duration} onChange={(event) => onUpdateRow(row.rowId, { duration: event.target.value })} />
          </label>
        ) : null}
        {canRemove ? (
          <button type="button" className="table-action danger" onClick={() => onRemoveRow(row.rowId)}>Remove subject</button>
        ) : null}
      </div>

      <ExamGroupBankPicker
        session={session}
        existingBankIds={existingBankIds}
        onImport={(imported) => onUpdateRow(row.rowId, { questions: [...row.questions, ...imported] })}
      />

      {row.examFormat === "objective" ? <ExamGroupDocumentImport onImport={addFromImport} /> : null}

      <div className="exam-builder-list">
        {row.questions.map((question, index) => (
          <ExamGroupQuestionRow
            key={question.id}
            question={question}
            index={index}
            examFormat={row.examFormat}
            onUpdate={(patch) => updateQuestion(question.id, patch)}
            onRemove={() => removeQuestion(question.id)}
          />
        ))}
      </div>
      <button type="button" className="btn-secondary" onClick={addQuestion}>+ Add question manually</button>
    </article>
  );
}

let examGroupRowSeq = 0;
const newExamGroupRow = (examFormat = "objective") => ({
  rowId: `subject-row-${Date.now()}-${examGroupRowSeq++}`,
  subjectId: "",
  examFormat,
  duration: "60",
  questions: [{ ...newBuilderQuestion(defaultQuestionTypeForFormat(examFormat)) }],
});

/* Bundles multiple subject-exams under one shared Exam PIN - each subject
   still goes through create_exam_group as a fully normal Exam row (own
   questions, own grading), so this component's only job is collecting one
   payload covering all of them plus the group-level timing choice. */
export function ExamGroupBuilder({
  session,
  classOptions = [],
  subjectOptions = [],
  onCreateExamGroup,
  onBackToList,
}) {
  const [groupForm, setGroupForm] = useState({
    title: "",
    classId: "",
    timingMode: ExamGroupBuilder.TIMING_GENERAL,
    duration: "60",
    startDate: "",
    endDate: "",
    instructions: "",
    randomizeQuestions: true,
  });
  const [rows, setRows] = useState([newExamGroupRow()]);
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [createdPin, setCreatedPin] = useState(null);
  const [interfaceStyle, setInterfaceStyle] = useState("classic");
  const [pendingGroupPublish, setPendingGroupPublish] = useState(false);
  const isNonK12School = (session?.school?.school_type || session?.school?.schoolType || "k12") === "non_k12";

  const setGroupField = (field, value) => setGroupForm((previous) => ({ ...previous, [field]: value }));
  const updateRow = (rowId, patch) => setRows((previous) => previous.map((row) => (row.rowId === rowId ? { ...row, ...patch } : row)));
  const addRow = () => setRows((previous) => [...previous, newExamGroupRow()]);
  const removeRow = (rowId) => setRows((previous) => previous.filter((row) => row.rowId !== rowId));

  const submitGroup = async ({ publish }) => {
    setError("");
    setFeedback("");
    if (!groupForm.title.trim() || !groupForm.startDate || !groupForm.endDate) {
      setError("Exam Group title, start date, and end date are required.");
      return;
    }
    if (groupForm.timingMode === ExamGroupBuilder.TIMING_GENERAL && (!Number(groupForm.duration) || Number(groupForm.duration) <= 0)) {
      setError("Enter a general exam duration for the group.");
      return;
    }
    if (!rows.length || rows.some((row) => !row.subjectId)) {
      setError("Every subject row needs a subject selected.");
      return;
    }
    const subjectIds = rows.map((row) => row.subjectId);
    if (new Set(subjectIds).size !== subjectIds.length) {
      setError("Each subject can only be added once to an Exam Group.");
      return;
    }
    if (groupForm.timingMode === ExamGroupBuilder.TIMING_PER_SUBJECT && rows.some((row) => !Number(row.duration) || Number(row.duration) <= 0)) {
      setError("Enter a duration for every subject.");
      return;
    }
    if (publish && rows.some((row) => row.questions.length === 0)) {
      setError("Every subject needs at least one question before publishing.");
      return;
    }

    setSaving(true);
    try {
      const payload = {
        title: groupForm.title.trim(),
        class_id: groupForm.classId || "",
        timing_mode: groupForm.timingMode,
        duration_minutes: groupForm.timingMode === ExamGroupBuilder.TIMING_GENERAL ? Number(groupForm.duration) : undefined,
        start_date: makeDateTime(groupForm.startDate),
        end_date: makeDateTime(groupForm.endDate),
        instructions: groupForm.instructions,
        shuffle_questions: groupForm.randomizeQuestions,
        is_published: publish,
        interface_style: interfaceStyle,
        subjects: rows.map((row) => ({
          subject_id: row.subjectId,
          exam_format: row.examFormat,
          duration_minutes: groupForm.timingMode === ExamGroupBuilder.TIMING_PER_SUBJECT ? Number(row.duration) : undefined,
          questions: row.questions.map(buildPreparedQuestion),
        })),
      };
      const result = await onCreateExamGroup(payload);
      if (publish && result?.group?.id) {
        const pinResult = await requestJson(session, "POST", "/api/app/exams/pins/", {
          group_id: result.group.id,
          usage_policy: "reusable",
          expires_at: payload.end_date,
        });
        setCreatedPin({ pin: pinResult.plain_pin || "", groupTitle: payload.title });
        setFeedback("Exam Group published. Share the CBT PIN with eligible students.");
      } else {
        setFeedback(result?.message || (publish ? "Exam Group published." : "Exam Group draft saved."));
      }
    } catch (submitError) {
      setError(submitError.message || "Could not save the Exam Group.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="screen-grid">
      <div className="screen-hero">
        <div className="screen-hero-title-row">
          <h2>Exam Group</h2>
          {onBackToList ? <button type="button" className="btn-secondary" onClick={onBackToList}>Back</button> : null}
        </div>
        <p>Bundle multiple subjects under one shared Exam PIN. Students enter the PIN once and choose which subject to take.</p>
      </div>

      {(feedback || error) ? (
        <div className={`form-feedback ${error ? "error" : "success"}`}>{error || feedback}</div>
      ) : null}

      <article className="app-panel">
        <div className="panel-form-grid">
          <label className="panel-field full">
            Exam Group Title
            <input value={groupForm.title} onChange={(event) => setGroupField("title", event.target.value)} placeholder="SS2 First Term Mock Exams" />
          </label>
          <label className="panel-field">
            Class
            <select value={groupForm.classId} onChange={(event) => setGroupField("classId", event.target.value)}>
              <option value="">All classes</option>
              {classOptions.map((item) => <option key={item.id} value={item.id}>{item.label || item.name}</option>)}
            </select>
          </label>
          <label className="panel-field">
            Timing
            <select value={groupForm.timingMode} onChange={(event) => setGroupField("timingMode", event.target.value)}>
              <option value={ExamGroupBuilder.TIMING_GENERAL}>One duration for all subjects</option>
              <option value={ExamGroupBuilder.TIMING_PER_SUBJECT}>Individual duration per subject</option>
            </select>
          </label>
          {groupForm.timingMode === ExamGroupBuilder.TIMING_GENERAL ? (
            <label className="panel-field">
              Duration (minutes, applies to every subject)
              <input type="number" min="1" value={groupForm.duration} onChange={(event) => setGroupField("duration", event.target.value)} />
            </label>
          ) : null}
          <label className="panel-field">
            Start Date
            <input type="datetime-local" value={groupForm.startDate} onChange={(event) => setGroupField("startDate", event.target.value)} />
          </label>
          <label className="panel-field">
            End Date
            <input type="datetime-local" value={groupForm.endDate} onChange={(event) => setGroupField("endDate", event.target.value)} />
          </label>
          <label className="panel-field full">
            Instructions for Students
            <textarea value={groupForm.instructions} onChange={(event) => setGroupField("instructions", event.target.value)} rows={3} />
          </label>
          <label className="panel-field full checkbox-field">
            <input
              type="checkbox"
              checked={groupForm.randomizeQuestions}
              onChange={(event) => setGroupField("randomizeQuestions", event.target.checked)}
            />
            Shuffle the questions for each student, for every subject in this group
          </label>
        </div>
      </article>

      {rows.map((row) => (
        <ExamGroupSubjectPanel
          key={row.rowId}
          session={session}
          row={row}
          subjectOptions={subjectOptions}
          timingMode={groupForm.timingMode}
          onUpdateRow={updateRow}
          onRemoveRow={removeRow}
          canRemove={rows.length > 1}
        />
      ))}
      <button type="button" className="btn-secondary" onClick={addRow}>+ Add subject</button>

      <div className="panel-form-actions">
        <button type="button" disabled={saving} onClick={() => submitGroup({ publish: false })}>
          {saving ? <><Spinner /> Saving...</> : "Save Draft"}
        </button>
        <button
          type="button"
          className="btn-secondary"
          disabled={saving}
          onClick={() => { if (isNonK12School) setPendingGroupPublish(true); else submitGroup({ publish: true }); }}
        >
          Publish Exam Group
        </button>
      </div>

      {pendingGroupPublish ? (
        <div
          className="modal-overlay"
          role="dialog"
          aria-modal="true"
          aria-labelledby="publish-exam-group-title"
          onClick={(event) => { if (event.target === event.currentTarget) setPendingGroupPublish(false); }}
        >
          <article className="app-panel edit-modal-card" style={{ maxWidth: "28rem" }}>
            <div className="edit-modal-head">
              <div>
                <h3 id="publish-exam-group-title">Publish this Exam Group?</h3>
                <p>Once published, eligible students will be able to access every subject with the shared Exam PIN.</p>
              </div>
              <button type="button" className="edit-modal-close" onClick={() => setPendingGroupPublish(false)} aria-label="Close">×</button>
            </div>
            <ExamInterfaceStylePicker value={interfaceStyle} onChange={setInterfaceStyle} />
            <div className="panel-form-actions">
              <button
                type="button"
                disabled={saving}
                onClick={() => { setPendingGroupPublish(false); submitGroup({ publish: true }); }}
              >
                {saving ? <><Spinner size={14} /> Publishing...</> : "Publish Exam Group"}
              </button>
              <button type="button" className="btn-secondary" onClick={() => setPendingGroupPublish(false)} disabled={saving}>Cancel</button>
            </div>
          </article>
        </div>
      ) : null}

      {createdPin ? (
        <div className="modal-overlay" role="dialog" aria-modal="true" onClick={(event) => { if (event.target === event.currentTarget) setCreatedPin(null); }}>
          <article className="app-panel edit-modal-card">
            <div className="edit-modal-head">
              <div>
                <h3>Exam Group PIN</h3>
                <p className="panel-sub">{createdPin.groupTitle}</p>
              </div>
              <button type="button" className="edit-modal-close" onClick={() => setCreatedPin(null)} aria-label="Close">×</button>
            </div>
            <p className="eg-pin-display">{createdPin.pin}</p>
            <div className="panel-form-actions">
              <button
                type="button"
                onClick={async () => {
                  try { await navigator.clipboard.writeText(createdPin.pin); } catch { /* clipboard may be unavailable */ }
                }}
              >
                Copy PIN
              </button>
              <button type="button" className="btn-secondary" onClick={() => setCreatedPin(null)}>Done</button>
            </div>
          </article>
        </div>
      ) : null}
    </section>
  );
}
ExamGroupBuilder.TIMING_GENERAL = "general";
ExamGroupBuilder.TIMING_PER_SUBJECT = "per_subject";

// Self-contained: fetches its own queue and per-attempt answers, so it drops
// into either dashboard as <TheoryGradingPanel session={session} /> with no
// extra prop-threading through App.jsx - unlike TeacherExamBuilder there is
// no existing results table on the teacher side to hook a "Grade" action
// into (confirmed: teacher_dashboard's cbt_results is only ever used for an
// average-score number, never rendered as a list), so this panel owns its
// own queue view rather than depending on one.
export function TheoryGradingPanel({ session }) {
  const [queue, setQueue] = useState([]);
  const [queueLoading, setQueueLoading] = useState(true);
  const [queueError, setQueueError] = useState("");
  const [selectedAttemptId, setSelectedAttemptId] = useState(null);
  const [attemptDetail, setAttemptDetail] = useState(null);
  const [answers, setAnswers] = useState([]);
  const [answersLoading, setAnswersLoading] = useState(false);
  const [answersError, setAnswersError] = useState("");
  const [drafts, setDrafts] = useState({});
  const [savingAnswerId, setSavingAnswerId] = useState(null);
  const [publishing, setPublishing] = useState(false);
  const [publishMessage, setPublishMessage] = useState("");

  const loadQueue = useCallback(async () => {
    setQueueLoading(true);
    setQueueError("");
    try {
      const result = await requestJson(session, "GET", "/api/exams/theory/queue/");
      setQueue(result.attempts || []);
    } catch (error) {
      setQueueError(error.message || "Could not load the grading queue.");
    } finally {
      setQueueLoading(false);
    }
  }, [session]);

  useEffect(() => {
    loadQueue();
  }, [loadQueue]);

  const openAttempt = async (attemptId) => {
    setSelectedAttemptId(attemptId);
    setAnswersLoading(true);
    setAnswersError("");
    setPublishMessage("");
    try {
      const result = await requestJson(session, "GET", `/api/exams/attempt/${attemptId}/theory-answers/`);
      setAttemptDetail(result);
      setAnswers(result.answers || []);
      setDrafts(
        Object.fromEntries(
          (result.answers || []).map((answer) => [answer.answer_id, { score: answer.score ?? "", feedback: answer.teacher_feedback || "" }])
        )
      );
    } catch (error) {
      setAnswersError(error.message || "Could not load this student's theory answers.");
    } finally {
      setAnswersLoading(false);
    }
  };

  const closeAttempt = () => {
    setSelectedAttemptId(null);
    setAttemptDetail(null);
    setAnswers([]);
    setDrafts({});
    setPublishMessage("");
  };

  const saveGrade = async (answerId) => {
    const draft = drafts[answerId] || {};
    setSavingAnswerId(answerId);
    setAnswersError("");
    try {
      const result = await requestJson(
        session, "POST", `/api/exams/attempt/${selectedAttemptId}/theory-answers/${answerId}/grade/`,
        { score: Number(draft.score), feedback: draft.feedback || "" }
      );
      setAnswers((previous) => previous.map((answer) => (answer.answer_id === answerId ? { ...answer, score: result.score, teacher_feedback: result.teacher_feedback } : answer)));
    } catch (error) {
      setAnswersError(error.message || "Could not save this score.");
    } finally {
      setSavingAnswerId(null);
    }
  };

  const allGraded = answers.length > 0 && answers.every((answer) => answer.score !== null && answer.score !== undefined);

  const publishResults = async () => {
    setPublishing(true);
    setAnswersError("");
    try {
      const result = await requestJson(session, "POST", `/api/exams/attempt/${selectedAttemptId}/publish-theory-grades/`);
      setPublishMessage(`Results published: ${result.score}/${result.total_points} (${result.percentage}%).`);
      setQueue((previous) => previous.filter((row) => row.attempt_id !== selectedAttemptId));
    } catch (error) {
      setAnswersError(error.message || "Could not publish results.");
    } finally {
      setPublishing(false);
    }
  };

  const scoredCount = answers.filter((answer) => answer.score !== null && answer.score !== undefined).length;
  const setDraftScore = (answerId, score) =>
    setDrafts((previous) => ({ ...previous, [answerId]: { ...previous[answerId], score: String(score) } }));

  if (selectedAttemptId) {
    return (
      <article className="app-panel theory-grading-panel">
        <div className="panel-head">
          <div>
            <h3>Marking {attemptDetail?.student_name || "student"}</h3>
            <p>{attemptDetail?.exam_title || "Exam"}</p>
          </div>
          <button type="button" className="table-action" onClick={closeAttempt}>← Back to the queue</button>
        </div>
        {answersLoading ? (
          <p className="panel-empty">Opening the script…</p>
        ) : answers.length === 0 ? (
          <p className="panel-empty">This attempt has no written answers to mark.</p>
        ) : (
          <>
            <div className="theory-progress" role="progressbar" aria-valuemin={0} aria-valuemax={answers.length} aria-valuenow={scoredCount} aria-label="Answers scored">
              <span>{scoredCount} of {answers.length} answers scored</span>
              <i style={{ "--pct": `${Math.round((scoredCount / answers.length) * 100)}%` }} />
            </div>
            <div className="panel-list theory-answers">
              {answers.map((answer, index) => {
                const draftScore = drafts[answer.answer_id]?.score ?? "";
                const isScored = answer.score !== null && answer.score !== undefined;
                const points = Number(answer.points) || 0;
                return (
                  <div key={answer.answer_id} className={`message-item theory-answer-card${isScored ? " is-scored" : ""}`}>
                    <div className="message-head">
                      <span className="theory-answer-card__n">{index + 1}</span>
                      <p>{answer.question_text}</p>
                      <small>{answer.points} mark{answer.points === 1 ? "" : "s"}</small>
                    </div>
                    {answer.passage?.passage_text ? <p className="message-meta">{answer.passage.passage_text}</p> : null}
                    {answer.image ? <img className="question-builder-image-preview" src={answer.image} alt="Question" /> : null}
                    {answer.attachment ? (
                      <a href={answer.attachment} target="_blank" rel="noreferrer" className="question-attachment-link">📎 View attached file</a>
                    ) : null}
                    <div className="theory-answer">
                      <span className="theory-answer__label">Student's answer</span>
                      <p className="message-body">{answer.answer_text || <em>No answer submitted.</em>}</p>
                    </div>
                    <div className="panel-form-grid">
                      <label className="panel-field">
                        Score (out of {answer.points})
                        <input
                          type="number"
                          min="0"
                          max={answer.points}
                          value={draftScore}
                          onChange={(event) => setDraftScore(answer.answer_id, event.target.value)}
                        />
                        <span className="theory-quick" role="group" aria-label="Quick scores">
                          <button type="button" onClick={() => setDraftScore(answer.answer_id, points)}>Full marks</button>
                          {points > 1 ? <button type="button" onClick={() => setDraftScore(answer.answer_id, Math.round((points / 2) * 100) / 100)}>Half</button> : null}
                          <button type="button" onClick={() => setDraftScore(answer.answer_id, 0)}>Zero</button>
                        </span>
                      </label>
                      <label className="panel-field full">
                        Feedback for the student (optional)
                        <FormattedTextarea
                          value={drafts[answer.answer_id]?.feedback || ""}
                          onChange={(event) => setDrafts((previous) => ({ ...previous, [answer.answer_id]: { ...previous[answer.answer_id], feedback: event.target.value } }))}
                          rows={2}
                        />
                      </label>
                    </div>
                    <div className="panel-form-actions">
                      {isScored ? <span className="theory-scored">Saved · {answer.score}/{answer.points}</span> : null}
                      <button type="button" onClick={() => saveGrade(answer.answer_id)} disabled={savingAnswerId === answer.answer_id || draftScore === ""}>
                        {savingAnswerId === answer.answer_id ? <><Spinner size={12} /> Saving…</> : isScored ? "Update score" : "Save score"}
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          </>
        )}
        {answersError ? <p className="form-feedback error">{answersError}</p> : null}
        {publishMessage ? <p className="form-feedback success">{publishMessage}</p> : null}
        <div className="panel-form-actions theory-publish">
          {!allGraded && !publishMessage ? <small>Score every answer to publish this student's result.</small> : null}
          <button type="button" onClick={publishResults} disabled={!allGraded || publishing || Boolean(publishMessage)}>
            {publishing ? <><Spinner size={14} /> Publishing…</> : "Publish result"}
          </button>
        </div>
      </article>
    );
  }

  return (
    <article className="app-panel theory-grading-panel">
      <div className="panel-head">
        <div>
          <h3>Waiting for your score</h3>
          <p>{queue.length ? `${queue.length} ${queue.length === 1 ? "student has" : "students have"} written answers you haven't marked yet.` : "Students' written answers land here as soon as they submit."}</p>
        </div>
        <button type="button" className="table-action" onClick={loadQueue} disabled={queueLoading}>
          {queueLoading ? <><Spinner size={12} /> Refreshing…</> : "Refresh"}
        </button>
      </div>
      {queueError ? <p className="form-feedback error">{queueError}</p> : null}
      {queueLoading ? (
        <p className="panel-empty">Fetching your marking queue…</p>
      ) : queue.length === 0 ? (
        <div className="theory-caughtup">
          <svg viewBox="0 0 64 64" width="64" height="64" fill="none" aria-hidden="true">
            <circle cx="32" cy="32" r="28" className="theory-caughtup__bg" />
            <path d="m20 33 8 8 16-18" stroke="currentColor" strokeWidth="5" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <strong>You're all caught up</strong>
          <p>Nothing is waiting to be marked right now.</p>
        </div>
      ) : (
        <div className="table-scroll">
          <table className="data-table">
            <thead><tr><th>Student</th><th>Exam</th><th>Submitted</th><th><span className="visually-hidden">Action</span></th></tr></thead>
            <tbody>
              {queue.map((row) => (
                <tr key={row.attempt_id}>
                  <td><strong className="theory-queue-name">{row.student_name}</strong></td>
                  <td>{row.exam_title}</td>
                  <td>{formatDate(row.submitted_at)}</td>
                  <td className="table-action-cell">
                    <button
                      type="button"
                      className="table-action active primary"
                      onClick={() => openAttempt(row.attempt_id)}
                      disabled={answersLoading && selectedAttemptId === row.attempt_id}
                    >
                      {answersLoading && selectedAttemptId === row.attempt_id ? <><Spinner size={12} /> Opening…</> : "Start marking"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </article>
  );
}

export function TeacherPastExamsPanel({ session, onEditExam, onCreateExam, loadingExamId = "", editError = "" }) {
  const [exams, setExams] = useState([]);
  const [summary, setSummary] = useState({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("all");
  const [search, setSearch] = useState("");

  const loadExams = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const result = await requestJson(session, "GET", "/api/app/exams/");
      setExams(result.exams || []);
      setSummary(result.summary || {});
    } catch (loadError) {
      setError(loadError.message || "We couldn't load your exams. Please try again.");
    } finally {
      setLoading(false);
    }
  }, [session]);

  useEffect(() => {
    loadExams();
  }, [loadExams]);

  const now = Date.now();
  const timeOf = (value) => {
    const time = value ? new Date(value).getTime() : NaN;
    return Number.isNaN(time) ? null : time;
  };
  const isPastExam = (exam) => {
    const end = timeOf(exam.end_date || exam.start_date);
    return end === null ? false : end < now;
  };
  const isUpcomingExam = (exam) => {
    const start = timeOf(exam.start_date || exam.end_date);
    return start === null ? false : start >= now;
  };
  const pastExams = exams.filter(isPastExam);
  const upcomingExams = exams.filter(isUpcomingExam);
  const draftExams = exams.filter((exam) => !exam.is_published);

  // upcoming first (soonest at the top), then everything else newest-first
  const ordered = [...exams].sort((a, b) => {
    const aUp = isUpcomingExam(a);
    const bUp = isUpcomingExam(b);
    const aTime = timeOf(a.start_date || a.end_date) ?? 0;
    const bTime = timeOf(b.start_date || b.end_date) ?? 0;
    if (aUp && bUp) return aTime - bTime;
    if (aUp !== bUp) return aUp ? -1 : 1;
    return bTime - aTime;
  });
  const query = search.trim().toLowerCase();
  const visibleExams = ordered.filter((exam) => {
    if (filter === "past" && !isPastExam(exam)) return false;
    if (filter === "upcoming" && !isUpcomingExam(exam)) return false;
    if (filter === "drafts" && exam.is_published) return false;
    if (!query) return true;
    return [exam.title, exam.subject, exam.class_name].filter(Boolean).join(" ").toLowerCase().includes(query);
  });

  const filters = [
    ["all", "All", exams.length],
    ["upcoming", "Upcoming", upcomingExams.length],
    ["past", "Past", pastExams.length],
    ["drafts", "Drafts", draftExams.length],
  ];

  return (
    <div className="ts-exams-page">
      <div className="exam-review-grid">
        <MetricTile label="Total exams" value={summary.total_exams ?? exams.length} note="Everything you've created" icon={ClipboardList} tone="indigo" />
        <MetricTile label="Published" value={summary.published_exams ?? exams.length - draftExams.length} note="Visible to students" icon={FileCheck} tone="emerald" />
        <MetricTile label="Coming up" value={upcomingExams.length} note="Scheduled and waiting" icon={CalendarClock} tone="sky" />
        <MetricTile label="Finished" value={pastExams.length} note="Their window has closed" icon={Hourglass} tone="amber" />
      </div>

      <section className="app-panel teacher-past-exams-panel">
        <div className="ts-toolbar">
          <div className="segmented-control inbox-filter" role="group" aria-label="Filter exams">
            {filters.map(([key, label, count]) => (
              <button key={key} type="button" className={filter === key ? "active" : ""} aria-pressed={filter === key} onClick={() => setFilter(key)}>
                {label} <span className="ts-count">{count}</span>
              </button>
            ))}
          </div>
          <label className="ts-search ts-toolbar__search">
            <Search size={15} aria-hidden="true" />
            <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search by title, subject or class" aria-label="Search your exams" />
          </label>
          <div className="ts-toolbar__actions">
            <button type="button" className="table-action" onClick={loadExams} disabled={loading} title="Reload your exams">
              {loading ? <><Spinner size={12} /> Refreshing…</> : <><RefreshCw size={13} aria-hidden="true" /> Refresh</>}
            </button>
            {onCreateExam ? (
              <button type="button" className="ts-btn ts-btn--primary" onClick={onCreateExam}>
                <Plus size={15} aria-hidden="true" /> New exam
              </button>
            ) : null}
          </div>
        </div>

        {error ? <p className="form-feedback error">{error}</p> : null}
        {editError ? <p className="form-feedback error">{editError}</p> : null}

        {loading && !exams.length ? (
          <div className="ts-examrows-skeleton" aria-hidden="true">
            {[0, 1, 2, 3].map((row) => <Skeleton key={row} width="100%" height={76} radius={16} />)}
          </div>
        ) : visibleExams.length === 0 ? (
          <EmptyState
            art={exams.length ? "search" : "clipboard"}
            title={exams.length ? "No exams match that" : "You haven't set an exam yet"}
            message={
              exams.length
                ? "Try another filter or a different search."
                : "Build your first exam. It can be objective, theory or both, and it stays here as a draft until you send it."
            }
            action={!exams.length && onCreateExam ? <button type="button" className="ts-btn ts-btn--primary" onClick={onCreateExam}><Plus size={15} aria-hidden="true" /> Build an exam</button> : null}
          />
        ) : (
          <ul className="ts-examrows">
            {visibleExams.map((exam, index) => {
              const closed = isPastExam(exam);
              const upcoming = isUpcomingExam(exam);
              const when = exam.start_date || exam.end_date;
              const tile = dateTile(when);
              const opening = String(loadingExamId) === String(exam.id);
              return (
                <li key={exam.id} className="ts-examrow ts-reveal" data-tone={toneIndex(exam.subject || exam.title)} style={stagger(index, 35)}>
                  <span className="ts-examrow__date" aria-hidden="true"><b>{tile.day}</b><small>{tile.month}</small></span>
                  <div className="ts-examrow__main">
                    <strong>{exam.title || "Untitled exam"}</strong>
                    <span>{[exam.class_name || "All classes", exam.subject || "General"].join(" · ")}</span>
                    <span className="ts-examrow__when"><Clock3 size={12} aria-hidden="true" /> {relativeDay(when)}{clockTime(when) ? ` · ${clockTime(when)}` : ""}</span>
                  </div>
                  <div className="ts-examrow__badges">
                    <span className={`student-status-pill ${closed ? "pill-gray" : upcoming ? "pill-blue" : "pill-green"}`}>{closed ? "Closed" : upcoming ? "Scheduled" : "Open now"}</span>
                    <span className={`student-status-pill ${exam.is_published ? "pill-green" : "pill-amber"}`}>{exam.is_published ? "Published" : "Draft"}</span>
                  </div>
                  <div className="ts-examrow__count" title="Submissions so far">
                    <b>{exam.submissions ?? 0}</b>
                    <small>{Number(exam.submissions) === 1 ? "submission" : "submissions"}</small>
                  </div>
                  <div className="ts-examrow__actions">
                    <button type="button" className="table-action" onClick={() => onEditExam?.(exam.id)} disabled={opening}>
                      {opening ? <><Spinner size={12} /> Opening…</> : exam.is_published ? <><Pencil size={13} aria-hidden="true" /> View / edit</> : <><Pencil size={13} aria-hidden="true" /> Keep editing</>}
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </section>
    </div>
  );
}

export function ClassMessageComposer({ classOptions = [], departmentOptions = [], canBroadcastEveryone = false, onSend }) {
  const { t } = useTranslation();
  const hasDepartments = departmentOptions.length > 0;
  const [audience, setAudience] = useState("class");
  const [form, setForm] = useState({ classId: "", department: "", subject: "", body: "" });
  const [attachments, setAttachments] = useState([]);
  const [meetLink, setMeetLink] = useState("");
  const [showMeetField, setShowMeetField] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [error, setError] = useState("");
  const [isSending, setIsSending] = useState(false);
  const attachmentInputRef = useRef(null);

  useEffect(() => {
    if (classOptions.length === 0) {
      return;
    }
    setForm((previous) => ({
      ...previous,
      classId: previous.classId || classOptions[0].id,
    }));
  }, [classOptions]);

  useEffect(() => {
    if (departmentOptions.length === 0) {
      return;
    }
    setForm((previous) => ({
      ...previous,
      department: previous.department || departmentOptions[0],
    }));
  }, [departmentOptions]);

  const handleSubmit = async (event) => {
    event.preventDefault();
    if (audience === "class" && !form.classId) {
      setError(t("Choose a class before sending."));
      return;
    }
    if (audience === "department" && !form.department) {
      setError(t("Choose a department before sending."));
      return;
    }
    const trimmedMeetLink = audience === "everyone" ? "" : meetLink.trim();
    if (!form.body.trim() && attachments.length === 0 && !trimmedMeetLink) {
      setError(audience === "everyone" ? t("Write an announcement before sending.") : t("Write a message, choose an attachment, or add a meeting link before sending."));
      return;
    }
    if (trimmedMeetLink && !MEET_LINK_PATTERN.test(trimmedMeetLink)) {
      setError(t("That doesn't look like a Google Meet link (meet.google.com/xxx-xxxx-xxx)."));
      return;
    }
    setError("");
    setFeedback("");
    setIsSending(true);
    try {
      const result = await onSend({
        target: audience === "everyone" ? "school_broadcast" : audience,
        class_id: audience === "class" ? form.classId : undefined,
        department: audience === "department" ? form.department : undefined,
        subject: form.subject.trim(),
        body: form.body.trim(),
        attachments,
        meet_link: trimmedMeetLink,
      });
      setFeedback(result?.message || (trimmedMeetLink ? t("Meeting invite sent.") : audience === "everyone" ? t("Announcement published.") : t("Message sent.")));
      setForm((prev) => ({ ...prev, subject: "", body: "" }));
      setAttachments([]);
      setMeetLink("");
      setShowMeetField(false);
      if (attachmentInputRef.current) {
        attachmentInputRef.current.value = "";
      }
    } catch (sendError) {
      setError(sendError.message || t("Could not send message."));
    } finally {
      setIsSending(false);
    }
  };

  const canSubmit =
    audience === "class" ? classOptions.length > 0
    : audience === "department" ? departmentOptions.length > 0
    : true;
  const showAudiencePicker = hasDepartments || canBroadcastEveryone;

  return (
    <article className="app-panel class-message-panel">
      <div className="panel-head">
        <div className="ts-msgcompose__title">
          <span className="ts-msgcompose__icon" aria-hidden="true"><Megaphone size={18} /></span>
          <div>
            <h3>{hasDepartments ? t("Message a class or department") : t("Message a class")}</h3>
            <small>{t("Send an announcement, or a Google Meet invite, to everyone you pick.")}</small>
          </div>
        </div>
      </div>
      <form className="panel-form" onSubmit={handleSubmit}>
        <div className="panel-form-grid">
          {showAudiencePicker ? (
            <label className="panel-field">
              {t("Audience")}
              <select value={audience} onChange={(event) => setAudience(event.target.value)}>
                <option value="class">{t("A class")}</option>
                {hasDepartments ? <option value="department">{t("A staff department")}</option> : null}
                {canBroadcastEveryone ? <option value="everyone">{t("Everyone (school-wide announcement)")}</option> : null}
              </select>
            </label>
          ) : null}
          {audience === "class" ? (
            <label className="panel-field">
              {t("Class")}
              <select
                value={form.classId}
                onChange={(event) => setForm((prev) => ({ ...prev, classId: event.target.value }))}
              >
                <option value="">{t("Choose a class")}</option>
                {classOptions.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.label || item.name}
                  </option>
                ))}
              </select>
            </label>
          ) : audience === "department" ? (
            <label className="panel-field">
              {t("Department")}
              <select
                value={form.department}
                onChange={(event) => setForm((prev) => ({ ...prev, department: event.target.value }))}
              >
                <option value="">{t("Choose a department")}</option>
                {departmentOptions.map((item) => (
                  <option key={item} value={item}>{item}</option>
                ))}
              </select>
            </label>
          ) : null}
          <label className="panel-field">
            {t("Subject (optional)")}
            <input
              value={form.subject}
              onChange={(event) => setForm((prev) => ({ ...prev, subject: event.target.value }))}
              placeholder={t("e.g. Homework for Friday")}
            />
          </label>
          <label className="panel-field full">
            {t("Your message")}
            <textarea
              value={form.body}
              onChange={(event) => setForm((prev) => ({ ...prev, body: event.target.value }))}
              placeholder={t("What would you like them to know?")}
            />
          </label>
          <label className="panel-field full">
            {t("Attach files (up to 5)")}
            <input ref={attachmentInputRef} type="file" multiple onChange={(event) => setAttachments(Array.from(event.target.files || []).slice(0, 5))} />
            {attachments.length ? <small className="field-note">{attachments.map((file) => file.name).join(", ")}</small> : null}
          </label>
          {audience !== "everyone" ? (
            <div className="panel-field full">
              {showMeetField || meetLink ? (
                <MeetingLinkField value={meetLink} onChange={setMeetLink} disabled={isSending} />
              ) : (
                <button type="button" className="meeting-link-toggle-btn" onClick={() => setShowMeetField(true)}>
                  <Video size={14} aria-hidden="true" /> {t("Add a Google Meet invite")}
                </button>
              )}
            </div>
          ) : null}
        </div>
        {error ? <p className="form-feedback error">{error}</p> : null}
        {feedback ? <p className="form-feedback success">{feedback}</p> : null}
        <div className="panel-form-actions">
          <button type="submit" disabled={isSending || !canSubmit}>
            {isSending ? <><Spinner size={14} /> {t("Sending…")}</> : <><Send size={15} aria-hidden="true" /> {audience === "everyone" ? t("Publish announcement") : meetLink.trim() ? t("Send meeting invite") : t("Send")}</>}
          </button>
        </div>
      </form>
    </article>
  );
}


