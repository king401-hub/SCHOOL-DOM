import i18next from "i18next";
import { initReactI18next } from "react-i18next";
import { COUNTRY_TO_LANGUAGE, RESOURCES, RTL_LANGUAGES } from "./translations";

const STORAGE_KEY = "schooldom_lang";
const STORAGE_USER_SET_KEY = "schooldom_lang_user_set";
const GEOIP_ENDPOINT = "https://get.geojs.io/v1/ip/country.json";

function readStoredLanguage() {
  try {
    return window.localStorage.getItem(STORAGE_KEY) || "";
  } catch {
    return "";
  }
}

function hasUserChosenLanguage() {
  try {
    return window.localStorage.getItem(STORAGE_USER_SET_KEY) === "true";
  } catch {
    return false;
  }
}

export function applyDocumentDirection(languageCode) {
  const dir = RTL_LANGUAGES.includes(languageCode) ? "rtl" : "ltr";
  document.documentElement.setAttribute("lang", languageCode);
  document.documentElement.setAttribute("dir", dir);
}

// Called by the language switcher when a person explicitly picks a language.
// Marking it "user set" means auto-detection never overrides it again, even
// if they open the app from a different country later.
export function setLanguage(languageCode, { userSet = true } = {}) {
  i18next.changeLanguage(languageCode);
  applyDocumentDirection(languageCode);
  try {
    window.localStorage.setItem(STORAGE_KEY, languageCode);
    if (userSet) {
      window.localStorage.setItem(STORAGE_USER_SET_KEY, "true");
    }
  } catch {
    // Private browsing / storage disabled - language still applies for this
    // tab via the i18next instance, it just won't persist across reloads.
  }
}

// Runs once per app load. If the person has never manually chosen a
// language, asks a free, keyless geo-IP lookup for their country and
// switches language accordingly (without marking it "user set", so it keeps
// following them if they travel, until they pick one themselves).
export async function detectLanguageFromIp() {
  if (hasUserChosenLanguage()) return;
  try {
    const response = await fetch(GEOIP_ENDPOINT, { signal: AbortSignal.timeout(4000) });
    if (!response.ok) return;
    const data = await response.json();
    // geojs's country.json returns the alpha-2 code as "country" (e.g. "NG"),
    // not "country_code" - verified live against https://get.geojs.io/v1/ip/country.json.
    const countryCode = (data?.country || "").toUpperCase();
    const languageCode = COUNTRY_TO_LANGUAGE[countryCode];
    if (languageCode && languageCode !== i18next.language) {
      setLanguage(languageCode, { userSet: false });
    }
  } catch {
    // Network/geoip unavailable - stay on whatever language is already
    // active (stored preference or the English default).
  }
}

const initialLanguage = readStoredLanguage() || "en";

i18next.use(initReactI18next).init({
  resources: RESOURCES,
  lng: initialLanguage,
  fallbackLng: "en",
  supportedLngs: ["en", "fr", "ar", "pt"],
  interpolation: { escapeValue: false },
  returnEmptyString: false,
});

applyDocumentDirection(initialLanguage);

export default i18next;
