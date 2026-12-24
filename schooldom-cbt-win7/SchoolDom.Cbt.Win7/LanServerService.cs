using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Text;
using System.Threading;

namespace SchoolDom.Cbt.Win7
{
    public class LanServerService
    {
        public const int Port = 4785;
        public const int DiscoveryPort = 4786;
        private const string DiscoveryQuery = "SCHOOLDOM_CBT_DISCOVER";

        // Matches TokenAllocation.EXPIRING_SOON_WINDOW_DAYS on the backend - long enough
        // that a school with genuinely poor connectivity (the whole reason this offline
        // app exists) isn't disrupted mid-exam-cycle, short enough it can't run indefinitely
        // on a stale check.
        private const int LicenseGraceMs = 7 * 24 * 60 * 60 * 1000;

        // How often the network-drift watcher re-checks the bound Ethernet adapter while
        // the server is running. Cheap and local-only (no network I/O), so a short interval
        // costs nothing.
        private const int NetworkWatchIntervalMs = 15000;

        private readonly LocalStore _store;

        /// <summary>
        /// Invoked right after a session is marked submitted and saved, so the admin app
        /// can kick off a background cloud upload attempt immediately instead of waiting
        /// for the next periodic retry tick or a manual click - see MainForm wiring this to
        /// CloudSyncService.TriggerResultSyncSoon(). Runs inline on the same ThreadPool
        /// thread that is about to send the student their "submitted" response, so it must
        /// never block; TriggerResultSyncSoon only ever starts a background Task and
        /// returns immediately, and this call is wrapped in try/catch so a problem here can
        /// never fail the student's actual submit.
        /// </summary>
        public Action OnResultSubmitted;

        private TcpListener _listener;
        private UdpClient _discovery;
        private Thread _serverThread;
        private Thread _discoveryThread;
        private volatile bool _running;
        private IPAddress _boundAddress;
        private string _boundAdapterName;
        private string _boundInterfaceKind;
        private string _selectionNote;
        private volatile string _networkWarning;
        private System.Threading.Timer _networkWatchTimer;

        public LanServerService(LocalStore store)
        {
            _store = store;
        }

        public bool IsRunning
        {
            get { return _running; }
        }

        /// <summary>
        /// The IPv4 address the CBT server is actually bound to right now, or null when
        /// not running. Whichever adapter type PreferredNetworkInterface selects - see
        /// DetectEthernet()/DetectWifi().
        /// </summary>
        public string BoundAddress
        {
            get { return _boundAddress != null ? _boundAddress.ToString() : null; }
        }

        public string BoundAdapterName
        {
            get { return _boundAdapterName; }
        }

        /// <summary>"Ethernet" or "Wi-Fi" - which kind of adapter is actually bound right now.</summary>
        public string BoundInterfaceKind
        {
            get { return _boundInterfaceKind; }
        }

        /// <summary>
        /// "ethernet" (default) or "wifi" - the admin's saved preference for which adapter
        /// type Start() should use. Ethernet is preferred out of the box; Wi-Fi is only ever
        /// used once the admin explicitly switches via SetPreferredNetworkInterface, e.g. for
        /// a room with no wired LAN run to it.
        /// </summary>
        public string PreferredNetworkInterface
        {
            get { return string.Equals(_store.State.PreferredNetworkInterface, "wifi", StringComparison.OrdinalIgnoreCase) ? "wifi" : "ethernet"; }
        }

        public void SetPreferredNetworkInterface(string kind)
        {
            _store.State.PreferredNetworkInterface = string.Equals(kind, "wifi", StringComparison.OrdinalIgnoreCase) ? "wifi" : "ethernet";
            _store.Save();
        }

        /// <summary>
        /// Non-null while running only if the bound adapter has since gone down, lost its
        /// IP, or been replaced by a new address - the dashboard shows this as a warning
        /// telling the admin to Restart. Deliberately does not tear down the running
        /// listener itself; a brief network flap or DHCP lease renewal must not disconnect
        /// students mid-exam.
        /// </summary>
        public string NetworkWarning
        {
            get { return _networkWarning; }
        }

        /// <summary>
        /// True when the last cloud check (an offline-sync pull or a license-key
        /// activation) reported an active CBT license, AND that check happened within
        /// the last 7 days as measured by Environment.TickCount - a monotonic counter
        /// that keeps advancing at a steady rate no matter what this PC's system
        /// clock/timezone is set to. This is deliberately NOT DateTime.Now/UtcNow: comparing
        /// a stored wall-clock timestamp against the current wall clock is exactly what
        /// would let someone wind the clock back to keep an expired/revoked license "valid"
        /// forever. unchecked subtraction correctly handles Int32 rollover (~24.9 days) as
        /// long as the actual gap is well under that, which our 7-day window always is -
        /// same reasoning as the Student CBT exam countdown's TickCount-based elapsed-time
        /// tracking (see that app's MainForm.cs).
        /// </summary>
        public bool HasValidLicenseGrace()
        {
            var state = _store.State;
            if (!state.LicenseIsActive) return false;
            if (!string.Equals(state.LicenseStatus, "active", StringComparison.OrdinalIgnoreCase)) return false;
            var elapsedMs = unchecked(Environment.TickCount - state.LicenseLastVerifiedTickCount);
            return elapsedMs >= 0 && elapsedMs < LicenseGraceMs;
        }

        public string Start()
        {
            if (_running) return SnapshotMessage();
            if (!HasValidLicenseGrace())
            {
                throw new InvalidOperationException("Your school's CBT license is inactive. Enter a license key or contact your admin.");
            }
            var useWifi = string.Equals(PreferredNetworkInterface, "wifi", StringComparison.OrdinalIgnoreCase);
            var selection = useWifi ? DetectWifi() : DetectEthernet();
            if (!selection.Success)
            {
                throw new InvalidOperationException(selection.Message);
            }
            // Bind directly to the chosen adapter's own address (not IPAddress.Any) so the
            // server only ever accepts connections arriving over that specific network - e.g.
            // while on Ethernet, a device reachable only via this PC's Wi-Fi (a phone hotspot,
            // or a separate Wi-Fi network the admin PC also happens to be joined to) cannot
            // reach it, matching "ignore the Wi-Fi adapter for CBT networking" unless the
            // admin has explicitly switched the preference to Wi-Fi.
            _boundAddress = selection.Address;
            _boundAdapterName = selection.AdapterName;
            _boundInterfaceKind = useWifi ? "Wi-Fi" : "Ethernet";
            _selectionNote = selection.Message;
            _networkWarning = null;
            _running = true;
            _listener = new TcpListener(_boundAddress, Port);
            _listener.Start();
            _serverThread = new Thread(ServerLoop) { IsBackground = true };
            _serverThread.Start();
            // The UDP discovery socket stays bound to IPAddress.Any - some Windows NIC
            // drivers only deliver broadcast packets to sockets bound that way, regardless of
            // which adapter they arrived on. The other adapter type is still excluded from
            // discovery because IsSameSubnet() below only ever compares against the bound
            // address.
            _discovery = new UdpClient(DiscoveryPort);
            _discoveryThread = new Thread(DiscoveryLoop) { IsBackground = true };
            _discoveryThread.Start();
            _networkWatchTimer = new System.Threading.Timer(_ => CheckNetworkDrift(), null, NetworkWatchIntervalMs, NetworkWatchIntervalMs);
            return SnapshotMessage();
        }

        public string Stop()
        {
            _running = false;
            try { if (_listener != null) _listener.Stop(); } catch { }
            try { if (_discovery != null) _discovery.Close(); } catch { }
            if (_networkWatchTimer != null) { _networkWatchTimer.Dispose(); _networkWatchTimer = null; }
            _boundAddress = null;
            _boundAdapterName = null;
            _boundInterfaceKind = null;
            _selectionNote = null;
            _networkWarning = null;
            return "LAN server stopped.";
        }

        /// <summary>
        /// Runs every NetworkWatchIntervalMs while the server is up. Re-detects the bound
        /// adapter kind and compares it to what Start() actually bound to - if the cable was
        /// pulled (or Wi-Fi dropped), the adapter went down, or DHCP handed out a new
        /// address, this raises NetworkWarning for the dashboard rather than silently
        /// continuing to advertise a dead address. It deliberately never stops the listener
        /// itself here: killing the socket out from under students mid-exam over a transient
        /// blip would be worse than a stale-but-visible warning until the admin clicks Restart.
        /// </summary>
        private void CheckNetworkDrift()
        {
            if (!_running || _boundAddress == null) return;
            var useWifi = string.Equals(_boundInterfaceKind, "Wi-Fi", StringComparison.OrdinalIgnoreCase);
            var current = useWifi ? DetectWifi() : DetectEthernet();
            if (current.Success && current.Address.Equals(_boundAddress))
            {
                _networkWarning = null;
                return;
            }
            _networkWarning = current.Success
                ? "This PC's " + _boundInterfaceKind + " IP changed to " + current.Address + " - click Restart to move the CBT server to it."
                : _boundInterfaceKind + " was disconnected. Students may lose their connection - reconnect it, then click Restart.";
        }

        public List<string> LocalUrls()
        {
            if (_boundAddress == null) return new List<string>();
            return new List<string> { "http://" + _boundAddress + ":" + Port };
        }

        public string SnapshotMessage()
        {
            if (_boundAddress == null) return "LAN server running. No LAN address found yet.";
            var message = "CBT Server (" + _boundInterfaceKind + "): http://" + _boundAddress + ":" + Port;
            if (!string.IsNullOrWhiteSpace(_selectionNote)) message += "\r\n" + _selectionNote;
            return message;
        }

        private void ServerLoop()
        {
            while (_running)
            {
                try
                {
                    var client = _listener.AcceptTcpClient();
                    ThreadPool.QueueUserWorkItem(_ => HandleClient(client));
                }
                catch
                {
                    if (_running) Thread.Sleep(250);
                }
            }
        }

        private void DiscoveryLoop()
        {
            EnsureDiscoveryToken();
            while (_running)
            {
                try
                {
                    var remote = new IPEndPoint(IPAddress.Any, 0);
                    var bytes = _discovery.Receive(ref remote);
                    var message = Encoding.UTF8.GetString(bytes);
                    // Accept legacy unauthenticated queries from same subnet only,
                    // and authenticated queries with the correct token from anywhere.
                    var expectedQuery = DiscoveryQuery + ":" + _store.State.DiscoveryToken;
                    var legacyQuery = DiscoveryQuery;
                    if (message != expectedQuery && message != legacyQuery) continue;
                    // Reject legacy unauthenticated queries from outside the local subnet
                    if (message == legacyQuery && !IsSameSubnet(remote.Address)) continue;
                    var payload = Encoding.UTF8.GetBytes(JsonUtil.Serialize(new Dictionary<string, object>
                    {
                        { "type", "SCHOOLDOM_CBT_ADMIN" },
                        { "name", DisplaySchoolName() },
                        { "port", Port },
                        { "urls", LocalUrls() },
                        { "exams", _store.State.Exams.Count },
                        { "students", _store.State.Students.Count },
                    }));
                    _discovery.Send(payload, payload.Length, remote);
                }
                catch
                {
                    if (_running) Thread.Sleep(250);
                }
            }
        }

        private void EnsureDiscoveryToken()
        {
            if (!string.IsNullOrWhiteSpace(_store.State.DiscoveryToken)) return;
            _store.State.DiscoveryToken = Guid.NewGuid().ToString("N");
            _store.Save();
        }

        private bool IsSameSubnet(IPAddress remote)
        {
            if (_boundAddress == null) return false;
            var localParts = _boundAddress.ToString().Split('.');
            var remoteParts = remote.ToString().Split('.');
            return localParts.Length == 4 && remoteParts.Length == 4 &&
                localParts[0] == remoteParts[0] && localParts[1] == remoteParts[1] && localParts[2] == remoteParts[2];
        }

        private void HandleClient(TcpClient client)
        {
            using (client)
            {
                try
                {
                    var stream = client.GetStream();
                    {
                        string method;
                        string path;
                        byte[] bodyBytes;
                        if (!TryReadHttpRequest(stream, out method, out path, out bodyBytes))
                        {
                            return;
                        }
                        // The body carries JSON (student answers, names, etc.) which can contain
                        // Yoruba/French/other non-ASCII text. Decoding it as UTF-8 (matching what
                        // LanClient.Post always sends) keeps those characters intact instead of
                        // turning them into '?' the way an ASCII decode would.
                        var bodyText = Encoding.UTF8.GetString(bodyBytes);

                        if (method == "OPTIONS")
                        {
                            WriteJson(stream, 200, new Dictionary<string, object> { { "ok", true } });
                        }
                        else if (method == "GET" && path == "/health")
                        {
                            WriteJson(stream, 200, SnapshotPayload());
                        }
                        else if (method == "GET" && path == "/api/package")
                        {
                            WriteJson(stream, 200, PackagePayload());
                        }
                        else if (method == "GET" && path == "/api/exams")
                        {
                            WriteJson(stream, 200, new Dictionary<string, object> { { "exams", _store.State.Exams } });
                        }
                        else if (method == "GET" && path == "/api/students")
                        {
                            WriteJson(stream, 200, new Dictionary<string, object> { { "students", _store.State.Students } });
                        }
                        else if (method == "POST" && path == "/api/login")
                        {
                            WriteJson(stream, 200, Login(bodyText));
                        }
                        else if (method == "POST" && path == "/api/start-session")
                        {
                            WriteJson(stream, 200, StartSession(bodyText));
                        }
                        else if (method == "GET" && path.StartsWith("/api/exams/", StringComparison.OrdinalIgnoreCase))
                        {
                            var examId = Uri.UnescapeDataString(path.Substring("/api/exams/".Length));
                            var exam = _store.State.Exams.FirstOrDefault(item => item.Id == examId);
                            if (exam == null) WriteJson(stream, 404, new Dictionary<string, object> { { "success", false }, { "message", "Exam not found." } });
                            else WriteJson(stream, 200, new Dictionary<string, object> { { "success", true }, { "exam", PublicExam(exam) }, { "payload", new Dictionary<string, object> { { "questions", exam.Questions } } } });
                        }
                        else if (method == "GET" && path.StartsWith("/api/sessions/", StringComparison.OrdinalIgnoreCase) && path.EndsWith("/exam", StringComparison.OrdinalIgnoreCase))
                        {
                            var sessionId = Uri.UnescapeDataString(path.Substring("/api/sessions/".Length, path.Length - "/api/sessions/".Length - "/exam".Length));
                            WriteJson(stream, 200, SessionExamDetail(sessionId));
                        }
                        else if (method == "POST" && path.StartsWith("/api/sessions/", StringComparison.OrdinalIgnoreCase) && path.EndsWith("/begin", StringComparison.OrdinalIgnoreCase))
                        {
                            var sessionId = Uri.UnescapeDataString(path.Substring("/api/sessions/".Length, path.Length - "/api/sessions/".Length - "/begin".Length));
                            WriteJson(stream, 200, BeginExam(sessionId));
                        }
                        else if (method == "POST" && path.StartsWith("/api/sessions/", StringComparison.OrdinalIgnoreCase) && path.EndsWith("/answers", StringComparison.OrdinalIgnoreCase))
                        {
                            var sessionId = Uri.UnescapeDataString(path.Substring("/api/sessions/".Length, path.Length - "/api/sessions/".Length - "/answers".Length));
                            WriteJson(stream, 200, SaveAnswers(sessionId, bodyText));
                        }
                        else if (method == "POST" && path.StartsWith("/api/sessions/", StringComparison.OrdinalIgnoreCase) && path.EndsWith("/submit", StringComparison.OrdinalIgnoreCase))
                        {
                            var sessionId = Uri.UnescapeDataString(path.Substring("/api/sessions/".Length, path.Length - "/api/sessions/".Length - "/submit".Length));
                            WriteJson(stream, 200, SubmitSession(sessionId, bodyText));
                        }
                        else if (method == "POST" && path.StartsWith("/api/sessions/", StringComparison.OrdinalIgnoreCase) && path.EndsWith("/focus-loss", StringComparison.OrdinalIgnoreCase))
                        {
                            var sessionId = Uri.UnescapeDataString(path.Substring("/api/sessions/".Length, path.Length - "/api/sessions/".Length - "/focus-loss".Length));
                            WriteJson(stream, 200, LogFocusLoss(sessionId, bodyText));
                        }
                        // Path shape: /api/groups/{groupId}/students/{studentId}/exams - a studentId
                        // in the path rather than a query string, since this server's own request
                        // parser (TryReadHttpRequest) discards everything after '?' and nothing else
                        // here has ever needed query params.
                        else if (method == "GET" && path.StartsWith("/api/groups/", StringComparison.OrdinalIgnoreCase) && path.EndsWith("/exams", StringComparison.OrdinalIgnoreCase))
                        {
                            var inner = path.Substring("/api/groups/".Length, path.Length - "/api/groups/".Length - "/exams".Length);
                            var parts = inner.Split(new[] { "/students/" }, StringSplitOptions.None);
                            var groupId = parts.Length > 0 ? Uri.UnescapeDataString(parts[0]) : "";
                            var studentId = parts.Length > 1 ? Uri.UnescapeDataString(parts[1]) : "";
                            WriteJson(stream, 200, GroupExamsForStudent(groupId, studentId));
                        }
                        else if (method == "POST" && path.StartsWith("/api/group-sessions/", StringComparison.OrdinalIgnoreCase) && path.EndsWith("/submit", StringComparison.OrdinalIgnoreCase))
                        {
                            var groupSessionId = Uri.UnescapeDataString(path.Substring("/api/group-sessions/".Length, path.Length - "/api/group-sessions/".Length - "/submit".Length));
                            WriteJson(stream, 200, SubmitGroupSession(groupSessionId, bodyText));
                        }
                        else if (method == "GET" && path == StudentAppDownloadPath)
                        {
                            WriteStudentAppFile(stream);
                        }
                        else
                        {
                            WriteJson(stream, 404, new Dictionary<string, object> { { "success", false }, { "message", "Not found." } });
                        }
                    }
                }
                catch
                {
                    try
                    {
                        WriteJson(client.GetStream(), 500, new Dictionary<string, object> { { "success", false }, { "message", "LAN server error." } });
                    }
                    catch { }
                }
            }
        }

        /// <summary>
        /// Reads one HTTP request off the raw socket without ever decoding the body as text
        /// until we know it is complete. The previous implementation wrapped the stream in a
        /// StreamReader(Encoding.ASCII) and read Content-Length BYTES into a CHAR buffer, which
        /// both mis-sized multi-byte UTF-8 bodies and replaced every non-ASCII byte (Yoruba,
        /// French, curly quotes, ...) with '?'. Reading raw bytes and decoding the body as UTF-8
        /// (matching what LanClient always sends) keeps that text intact.
        /// </summary>
        private static bool TryReadHttpRequest(NetworkStream stream, out string method, out string path, out byte[] bodyBytes)
        {
            method = "";
            path = "/";
            bodyBytes = new byte[0];

            var raw = new MemoryStream();
            var chunk = new byte[8192];
            int headerEnd = -1;
            while (headerEnd < 0)
            {
                var read = stream.Read(chunk, 0, chunk.Length);
                if (read <= 0) return raw.Length > 0;
                raw.Write(chunk, 0, read);
                headerEnd = FindHeaderEnd(raw.GetBuffer(), (int)raw.Length);
                if (raw.Length > 1 * 1024 * 1024) return false; // guard against a runaway/garbage header
            }

            var headerBytes = raw.GetBuffer();
            // Request lines and header names/values are always ASCII-safe per the HTTP spec.
            var headerText = Encoding.ASCII.GetString(headerBytes, 0, headerEnd);
            var lines = headerText.Split(new[] { "\r\n" }, StringSplitOptions.None);
            var requestParts = (lines.Length > 0 ? lines[0] : "").Split(' ');
            method = requestParts.Length > 0 ? requestParts[0] : "";
            path = requestParts.Length > 1 ? requestParts[1].Split('?')[0] : "/";

            var contentLength = 0;
            foreach (var line in lines)
            {
                if (line.StartsWith("Content-Length:", StringComparison.OrdinalIgnoreCase))
                {
                    int.TryParse(line.Substring("Content-Length:".Length).Trim(), out contentLength);
                }
            }
            if (contentLength <= 0)
            {
                bodyBytes = new byte[0];
                return true;
            }

            var bodyStart = headerEnd + 4; // skip the blank line's \r\n\r\n
            var alreadyBuffered = (int)raw.Length - bodyStart;
            var body = new MemoryStream(contentLength);
            if (alreadyBuffered > 0)
            {
                body.Write(headerBytes, bodyStart, Math.Min(alreadyBuffered, contentLength));
            }
            while (body.Length < contentLength)
            {
                var toRead = Math.Min(chunk.Length, contentLength - (int)body.Length);
                var read = stream.Read(chunk, 0, toRead);
                if (read <= 0) break;
                body.Write(chunk, 0, read);
            }
            bodyBytes = body.ToArray();
            return true;
        }

        private static int FindHeaderEnd(byte[] buffer, int length)
        {
            for (var i = 0; i + 3 < length; i++)
            {
                if (buffer[i] == (byte)'\r' && buffer[i + 1] == (byte)'\n' && buffer[i + 2] == (byte)'\r' && buffer[i + 3] == (byte)'\n')
                    return i;
            }
            return -1;
        }

        private Dictionary<string, object> SnapshotPayload()
        {
            return new Dictionary<string, object>
            {
                { "ok", true },
                { "app", "SchoolDom Admin Sync Win7" },
                { "school", SchoolPayload() },
                { "port", Port },
                { "addresses", _boundAddress != null ? new List<string> { _boundAddress.ToString() } : new List<string>() },
                { "urls", LocalUrls() },
                { "running", _running },
                { "exams", _store.State.Exams.Count },
                { "students", _store.State.Students.Count },
                { "updated_at", JsonUtil.IsoNow() },
                // See AppState.StudentSettingsPinHash - a one-way hash, never the plaintext
                // PIN, so a Student CBT terminal can adopt it without ever learning the PIN
                // itself (it still needs a human to type the matching PIN to pass the gate).
                { "settings_pin_hash", _store.State.StudentSettingsPinHash ?? "" },
                // Lets a Student CBT terminal already on this LAN discover an update from the
                // same /health call it already makes at startup (BeginDiscovery), instead of a
                // separate request. Blank version means "nothing to offer" - see
                // StudentAppVersion(). student_app_download_path never changes; it's only
                // here so the client doesn't need to hardcode the route.
                { "student_app_version", StudentAppVersion() },
                { "student_app_download_path", StudentAppDownloadPath },
            };
        }

        private const string StudentAppDownloadPath = "/api/student-app/download";
        private const string StudentAppExeFileName = "SchoolDomStudentCBT-Win7.exe";

        // Same file MainForm.InstallStudentApp already bundles/launches from this app's own
        // install directory - reused here so there is exactly one place that decides which
        // file "the student app" means, not two that could drift apart.
        private static string StudentAppBundledPath()
        {
            return Path.Combine(AppDomain.CurrentDomain.BaseDirectory, StudentAppExeFileName);
        }

        private static bool IsValidStudentAppFile(string path)
        {
            if (string.IsNullOrWhiteSpace(path) || !File.Exists(path)) return false;
            // Same 512KB floor as MainForm.IsValidInstaller - cheap guard against offering a
            // zero-byte or truncated placeholder as a real update.
            return new FileInfo(path).Length >= 512 * 1024;
        }

        private static string StudentAppVersion()
        {
            try
            {
                var path = StudentAppBundledPath();
                if (!IsValidStudentAppFile(path)) return "";
                return FileVersionInfo.GetVersionInfo(path).FileVersion ?? "";
            }
            catch
            {
                return "";
            }
        }

        // Login never starts a session by itself, even when exactly one exam matches -
        // the student always sees the Available Exams screen first and explicitly picks
        // "Start Exam" (POST /api/start-session), which is what actually creates or
        // resumes the session. This used to auto-call StartSession here for the
        // single-match case, silently creating exam state before the student had chosen
        // anything.
        //
        // Exam visibility is by CLASS, not PIN - a blank/unset exam.ClassName means "all
        // classes" (mirrors the cloud's ExamListView: Q(class_group__isnull=True)), same
        // convention as everywhere else in this codebase. There is no PIN in this request
        // at all anymore; a student only ever needs their Student ID.
        private Dictionary<string, object> Login(string bodyText)
        {
            var body = JsonUtil.DeserializeObject(bodyText);
            var studentId = JsonUtil.Text(body.ContainsKey("studentId") ? body["studentId"] : body.ContainsKey("student_id") ? body["student_id"] : "").Trim();
            var student = _store.State.Students.FirstOrDefault(item => string.Equals(item.StudentId, studentId, StringComparison.OrdinalIgnoreCase));
            if (student == null) return new Dictionary<string, object> { { "success", false }, { "message", "Student ID was not found on the admin LAN server." } };
            if (!student.IsActive) return new Dictionary<string, object> { { "success", false }, { "message", "Your student account is inactive. Please contact your school administrator to renew your activation token." } };

            var studentClass = (student.ClassName ?? "").Trim();
            var classExams = _store.State.Exams.Where(exam =>
                string.IsNullOrWhiteSpace(exam.ClassName) || string.Equals(exam.ClassName.Trim(), studentClass, StringComparison.OrdinalIgnoreCase)
            );
            var visibleExams = classExams
                .Select(exam => new { exam, session = FindSessionFor(student, exam) })
                .Where(row => IsExamVisibleInList(ComputeAvailability(row.exam, row.session)))
                .ToList();

            // Zero exams (no assignment yet, or all submitted/ended) is a normal state, not
            // an error - the student screen already renders "no exams" for an empty list.
            return new Dictionary<string, object>
            {
                { "success", true },
                { "student", student },
                { "exams", visibleExams.Select(row => ExamChoicePayload(student, row.exam, row.session)).ToList() }
            };
        }

        // Single source of truth for exam availability, shared by the exam list
        // (ExamChoicePayload, via Login) AND the actual session-creation gate
        // (StartSession) - those two used to disagree (StartSession had no date check at
        // all), which is exactly what let a stale/direct POST bypass whatever the list
        // said. InProgress is checked before any date logic so an already-started session
        // stays resumable even past the exam's end date - unchanged, deliberate behavior.
        private enum ExamAvailability { Submitted, InProgress, Scheduled, Ended, Open }

        private static ExamAvailability ComputeAvailability(ExamRecord exam, SessionRecord session)
        {
            if (session != null && session.Status == "submitted") return ExamAvailability.Submitted;
            if (session != null) return ExamAvailability.InProgress;
            if (IsExamNotYetOpen(exam)) return ExamAvailability.Scheduled;
            if (IsExamExpired(exam)) return ExamAvailability.Ended;
            return ExamAvailability.Open;
        }

        private static bool IsExamStartable(ExamAvailability state)
        {
            return state == ExamAvailability.Open || state == ExamAvailability.InProgress;
        }

        // Already-submitted exams are never offered again (retaking requires an admin to
        // delete the result first). An exam whose window has closed stays hidden from
        // students who never started it - same as before this change; only "not yet open"
        // is new, and that one stays VISIBLE (as Scheduled) rather than hidden, so the
        // student can see what's coming instead of it just not existing.
        private static bool IsExamVisibleInList(ExamAvailability state)
        {
            return state != ExamAvailability.Submitted && state != ExamAvailability.Ended;
        }

        private static string AvailabilityLabel(ExamAvailability state)
        {
            switch (state)
            {
                case ExamAvailability.InProgress: return "In Progress";
                case ExamAvailability.Scheduled: return "Scheduled";
                case ExamAvailability.Ended: return "Ended";
                default: return "Not Started";
            }
        }

        private static bool IsExamNotYetOpen(ExamRecord exam)
        {
            if (string.IsNullOrWhiteSpace(exam.StartsAt)) return false;
            DateTime starts;
            return DateTime.TryParse(exam.StartsAt, null, System.Globalization.DateTimeStyles.RoundtripKind, out starts)
                && DateTime.UtcNow < starts.ToUniversalTime();
        }

        private static bool IsExamExpired(ExamRecord exam)
        {
            if (string.IsNullOrWhiteSpace(exam.EndsAt)) return false;
            DateTime ends;
            return DateTime.TryParse(exam.EndsAt, null, System.Globalization.DateTimeStyles.RoundtripKind, out ends)
                && DateTime.UtcNow > ends.ToUniversalTime();
        }

        private SessionRecord FindSessionFor(StudentRecord student, ExamRecord exam)
        {
            return _store.State.Sessions.FirstOrDefault(item => item.ExamId == exam.Id && string.Equals(item.StudentId, student.StudentId, StringComparison.OrdinalIgnoreCase));
        }

        private Dictionary<string, object> ExamChoicePayload(StudentRecord student, ExamRecord exam, SessionRecord session = null)
        {
            var payload = PublicExam(exam);
            var state = ComputeAvailability(exam, session ?? FindSessionFor(student, exam));
            payload["status"] = AvailabilityLabel(state);
            // Authoritative - the client must gate its Start/Resume button off this flag
            // alone, never by recomputing from start_date/end_date itself (same
            // never-trust-the-station-clock principle used throughout this offline app).
            payload["can_start"] = IsExamStartable(state);
            return payload;
        }

        private Dictionary<string, object> StartSession(string bodyText)
        {
            var body = JsonUtil.DeserializeObject(bodyText);
            var studentId = JsonUtil.Text(body.ContainsKey("studentId") ? body["studentId"] : body.ContainsKey("student_id") ? body["student_id"] : "").Trim();
            var examId = JsonUtil.Text(body.ContainsKey("examId") ? body["examId"] : body.ContainsKey("exam_id") ? body["exam_id"] : "").Trim();
            var student = _store.State.Students.FirstOrDefault(item => string.Equals(item.StudentId, studentId, StringComparison.OrdinalIgnoreCase));
            if (student == null) return new Dictionary<string, object> { { "success", false }, { "message", "Student ID was not found on the admin LAN server." } };
            var exam = _store.State.Exams.FirstOrDefault(item => item.Id == examId);
            if (exam == null) return new Dictionary<string, object> { { "success", false }, { "message", "Exam was not found on the admin LAN server." } };
            return StartSession(student, exam);
        }

        // internal (not private) so a same-assembly test can exercise it directly, same
        // reasoning as BeginExam.
        internal Dictionary<string, object> StartSession(StudentRecord student, ExamRecord exam)
        {
            var session = _store.State.Sessions.FirstOrDefault(item => item.ExamId == exam.Id && string.Equals(item.StudentId, student.StudentId, StringComparison.OrdinalIgnoreCase));
            if (session != null && session.Status == "submitted")
            {
                return new Dictionary<string, object> { { "success", false }, { "message", "This result has already been submitted. Ask the admin to delete the result before retaking." } };
            }
            if (session == null)
            {
                // The actual enforcement point: closes the gap where a direct POST to
                // /api/start-session with a stale/future exam id could start a session
                // outside its window regardless of what the Available Exams list showed.
                // An already-existing (in-progress) session always resumes unconditionally,
                // matching ComputeAvailability's InProgress-first rule - unaffected here.
                var state = ComputeAvailability(exam, null);
                if (!IsExamStartable(state))
                {
                    var message = state == ExamAvailability.Scheduled
                        ? "This exam is not yet available. It opens at " + FormatLocalDateTime(exam.StartsAt) + "."
                        : "This exam window has closed.";
                    return new Dictionary<string, object> { { "success", false }, { "message", message } };
                }
                var started = DateTime.UtcNow;
                session = new SessionRecord
                {
                    Id = "lan_session_" + Guid.NewGuid().ToString("N"),
                    ExamId = exam.Id,
                    StudentId = student.StudentId,
                    StudentName = student.FullName,
                    Status = "in_progress",
                    StartedAt = started.ToString("o"),
                    EndsAt = started.AddSeconds(Math.Max(60, exam.DurationSeconds)).ToString("o"),
                    SyncStatus = "pending",
                    // Computed once, here, at creation - never recomputed on a resume (the
                    // same idempotency reasoning as EndsAt in BeginExam). This is what
                    // actually gives THIS student their own independent order when the exam
                    // is set to shuffle, rather than every student in the hall sharing
                    // whatever single order happened to sync down from the cloud.
                    QuestionOrder = BuildQuestionOrder(exam)
                };
                session.AuditLogs.Add(new ActivityLogRecord { Type = "session_started", Message = "Student started exam on LAN.", CreatedAt = JsonUtil.IsoNow() });
                // Locked because this is a structural change (Add) to the same Sessions
                // list the background result-sync loop enumerates on another thread - see
                // LocalStore.Lock. Held only across the Add+Save, never near network I/O.
                lock (_store.Lock)
                {
                    _store.State.Sessions.Add(session);
                    _store.Save();
                }
            }
            else if (string.IsNullOrWhiteSpace(session.StudentName) || string.Equals(session.StudentName, session.StudentId, StringComparison.OrdinalIgnoreCase))
            {
                session.StudentName = student.FullName;
                _store.Save();
            }
            var result = new Dictionary<string, object> { { "success", true }, { "student", student }, { "exam", PublicExam(exam) }, { "session", session } };
            AddTimerFields(result, session);
            return result;
        }

        private Dictionary<string, object> SaveAnswers(string sessionId, string bodyText)
        {
            var session = FindSession(sessionId);
            if (session == null) return new Dictionary<string, object> { { "success", false }, { "message", "Session not found." } };
            if (session.Status == "submitted") return new Dictionary<string, object> { { "success", true }, { "session", session } };
            if (IsSessionExpired(session))
            {
                return new Dictionary<string, object> { { "success", false }, { "message", "Exam time has expired." } };
            }
            var body = JsonUtil.DeserializeObject(bodyText);
            session.Answers = body.ContainsKey("answers") ? NormalizeAnswers(body["answers"]) : session.Answers;
            _store.Save();
            var result = new Dictionary<string, object> { { "success", true }, { "session", session } };
            AddTimerFields(result, session);
            return result;
        }

        private Dictionary<string, object> SubmitSession(string sessionId, string bodyText)
        {
            var session = FindSession(sessionId);
            if (session == null) return new Dictionary<string, object> { { "success", false }, { "message", "Session not found." } };
            var body = JsonUtil.DeserializeObject(bodyText);
            // Accept final answers even if time just expired (grace: save whatever they have)
            if (body.ContainsKey("answers")) session.Answers = NormalizeAnswers(body["answers"]);
            session.Status = "submitted";
            session.SubmittedAt = JsonUtil.IsoNow();
            var reason = IsSessionExpired(session) ? "Time expired — auto-submitted on LAN." : "Student submitted exam on LAN.";
            session.AuditLogs.Add(new ActivityLogRecord { Type = "session_submitted", Message = reason, CreatedAt = JsonUtil.IsoNow() });
            _store.Save();
            var handler = OnResultSubmitted;
            if (handler != null)
            {
                try { handler(); } catch { /* must never fail the student's submit - see summary on OnResultSubmitted */ }
            }
            var submitResult = new Dictionary<string, object> { { "success", true }, { "session", session } };
            AddTimerFields(submitResult, session);
            return submitResult;
        }

        private static bool IsSessionExpired(SessionRecord session)
        {
            return RemainingSeconds(session) <= 0 && !string.IsNullOrWhiteSpace(session.EndsAt);
        }

        // This LAN admin machine's clock is the single source of truth for every session's
        // countdown - EndsAt was computed from it in the first place. Every response that
        // carries a session also carries the remaining seconds computed right here, so student
        // stations never need to compare EndsAt against their OWN clock (which may be minutes,
        // hours, or a whole timezone off from the admin PC in an offline exam hall).
        private static int RemainingSeconds(SessionRecord session)
        {
            if (session == null || string.IsNullOrWhiteSpace(session.EndsAt)) return 0;
            DateTime ends;
            if (!DateTime.TryParse(session.EndsAt, null, System.Globalization.DateTimeStyles.RoundtripKind, out ends)) return 0;
            var remaining = (ends.ToUniversalTime() - DateTime.UtcNow).TotalSeconds;
            return remaining > 0 ? (int)Math.Ceiling(remaining) : 0;
        }

        private static void AddTimerFields(Dictionary<string, object> response, SessionRecord session)
        {
            if (response == null || session == null) return;
            var remaining = RemainingSeconds(session);
            response["time_remaining_seconds"] = remaining;
            response["expired"] = remaining <= 0;
            response["server_time"] = JsonUtil.IsoNow();
        }

        // Idempotent by design: the FIRST call (ExamBeganAt still blank) is what pushes
        // EndsAt out past however long the student spent reading the untimed Instructions
        // screen, so that reading time doesn't eat into exam time. Every call after that -
        // which is exactly what happens on a resume after the student app crashes, freezes,
        // or is closed and reopened, since it walks the same StartSession -> Instructions ->
        // "Start Exam" -> BeginExam path as a fresh start - must NOT touch EndsAt again, or
        // every resume would silently hand the student a brand-new full-duration deadline
        // (and restarting the app would become a way to claim extra time). A resume also
        // skips the "exam record must still exist" check below on purpose: a session that
        // already began is valid to keep going on even if the exam was unpublished/deleted
        // in between, since nothing here needs to recompute from it.
        // internal (not private) so a same-assembly test can exercise its idempotency
        // directly, same reasoning as CloudSyncService.ApplyProcessedResults.
        internal Dictionary<string, object> BeginExam(string sessionId)
        {
            var session = FindSession(sessionId);
            if (session == null) return new Dictionary<string, object> { { "success", false }, { "message", "Session not found." } };
            if (session.Status == "submitted") return new Dictionary<string, object> { { "success", false }, { "message", "This exam has already been submitted." } };
            if (string.IsNullOrWhiteSpace(session.ExamBeganAt))
            {
                var exam = _store.State.Exams.FirstOrDefault(item => item.Id == session.ExamId);
                if (exam == null) return new Dictionary<string, object> { { "success", false }, { "message", "Exam record not found." } };
                var began = DateTime.UtcNow;
                session.ExamBeganAt = began.ToString("o");
                session.EndsAt = ResolveSessionEndsAt(exam, session.StudentId, began).ToString("o");
                session.AuditLogs.Add(new ActivityLogRecord { Type = "exam_began", Message = "Student entered exam mode on LAN.", CreatedAt = JsonUtil.IsoNow() });
                _store.Save();
            }
            var beginResult = new Dictionary<string, object> { { "success", true }, { "session", session } };
            AddTimerFields(beginResult, session);
            return beginResult;
        }

        private Dictionary<string, object> LogFocusLoss(string sessionId, string bodyText)
        {
            var session = FindSession(sessionId);
            if (session == null) return new Dictionary<string, object> { { "success", false }, { "message", "Session not found." } };
            session.FocusLossCount += 1;
            session.AuditLogs.Add(new ActivityLogRecord { Type = "focus_loss", Message = "Student left CBT window.", CreatedAt = JsonUtil.IsoNow() });
            _store.Save();
            return new Dictionary<string, object> { { "success", true }, { "session", session } };
        }

        private SessionRecord FindSession(string sessionId)
        {
            return _store.State.Sessions.FirstOrDefault(item => item.Id == sessionId);
        }

        // For a classic/WAEC exam, or a "jamb"-style exam with no group (shouldn't happen
        // in practice, but never crashes), this is exactly today's unchanged behavior:
        // began + this exam's own DurationSeconds. For a "jamb"-style ExamGroup, every
        // subject shares ONE deadline - whichever subject the student opens and begins
        // FIRST anchors a GroupSessionRecord for (GroupId, StudentId); every sibling
        // subject's own BeginExam call afterward reuses that same anchor instead of
        // computing a fresh deadline from its own DurationSeconds, which is what makes
        // the countdown shared across subjects rather than per-subject.
        private DateTime ResolveSessionEndsAt(ExamRecord exam, string studentId, DateTime began)
        {
            var fallback = began.AddSeconds(Math.Max(60, exam.DurationSeconds));
            if (string.IsNullOrWhiteSpace(exam.GroupId)) return fallback;
            var group = _store.State.ExamGroups.FirstOrDefault(item => item.Id == exam.GroupId);
            if (group == null || group.InterfaceStyle != ExamGroupRecord.InterfaceJamb) return fallback;

            lock (_store.Lock)
            {
                var groupSession = _store.State.GroupSessions.FirstOrDefault(item =>
                    item.GroupId == exam.GroupId && string.Equals(item.StudentId, studentId, StringComparison.OrdinalIgnoreCase));
                if (groupSession == null)
                {
                    groupSession = new GroupSessionRecord
                    {
                        Id = "group_session_" + Guid.NewGuid().ToString("N"),
                        GroupId = exam.GroupId,
                        StudentId = studentId,
                        StartedAt = began.ToString("o"),
                        EndsAt = fallback.ToString("o"),
                        Status = "in_progress",
                        SyncStatus = "pending"
                    };
                    _store.State.GroupSessions.Add(groupSession);
                    _store.Save();
                }
                DateTime anchored;
                if (DateTime.TryParse(groupSession.EndsAt, null, System.Globalization.DateTimeStyles.RoundtripKind, out anchored)) return anchored;
                return fallback;
            }
        }

        /// <summary>
        /// Everything the student app needs to render a JAMB-style group's subject-tab
        /// screen in one round trip: the group's shared timer state (once any subject in
        /// it has actually been begun) plus every sibling subject's own status/can_start/
        /// answered-count, matching ExamChoicePayload's existing per-exam shape.
        /// </summary>
        internal Dictionary<string, object> GroupExamsForStudent(string groupId, string studentId)
        {
            var group = _store.State.ExamGroups.FirstOrDefault(item => item.Id == groupId);
            if (group == null) return new Dictionary<string, object> { { "success", false }, { "message", "Exam group not found." } };
            var student = _store.State.Students.FirstOrDefault(item => string.Equals(item.StudentId, studentId, StringComparison.OrdinalIgnoreCase));
            if (student == null) return new Dictionary<string, object> { { "success", false }, { "message", "Student ID was not found on the admin LAN server." } };

            var subjectRows = new List<Dictionary<string, object>>();
            foreach (var exam in _store.State.Exams.Where(item => item.GroupId == groupId))
            {
                var session = FindSessionFor(student, exam);
                var payload = ExamChoicePayload(student, exam, session);
                payload["session_id"] = session != null ? session.Id : "";
                payload["answered_count"] = session != null ? session.Answers.Count : 0;
                subjectRows.Add(payload);
            }

            var groupSession = _store.State.GroupSessions.FirstOrDefault(item =>
                item.GroupId == groupId && string.Equals(item.StudentId, studentId, StringComparison.OrdinalIgnoreCase));
            var result = new Dictionary<string, object>
            {
                { "success", true },
                { "group", new Dictionary<string, object> { { "id", group.Id }, { "title", group.Title }, { "interface_style", group.InterfaceStyle } } },
                { "group_session_id", groupSession != null ? groupSession.Id : "" },
                { "exams", subjectRows },
                { "server_time", JsonUtil.IsoNow() }
            };
            if (groupSession != null)
            {
                DateTime ends;
                var remaining = 0;
                if (DateTime.TryParse(groupSession.EndsAt, null, System.Globalization.DateTimeStyles.RoundtripKind, out ends))
                {
                    var secs = (ends.ToUniversalTime() - DateTime.UtcNow).TotalSeconds;
                    remaining = secs > 0 ? (int)Math.Ceiling(secs) : 0;
                }
                result["time_remaining_seconds"] = remaining;
                result["expired"] = remaining <= 0;
                result["ends_at"] = groupSession.EndsAt;
            }
            return result;
        }

        /// <summary>
        /// One "Submit Test" click (or the shared timer reaching zero) ends every subject
        /// in the group at once: every sibling SessionRecord for this group+student runs
        /// through today's existing per-session SubmitSession, keeping all of that logic
        /// (audit log, OnResultSubmitted trigger, idempotent re-submit guard) unchanged
        /// and in one place. The request body's answers (if any) apply only to whichever
        /// exam the student was actively looking at when they submitted - every other
        /// sibling keeps whatever its own last autosave already recorded.
        /// </summary>
        internal Dictionary<string, object> SubmitGroupSession(string groupSessionId, string bodyText)
        {
            var groupSession = _store.State.GroupSessions.FirstOrDefault(item => item.Id == groupSessionId);
            if (groupSession == null) return new Dictionary<string, object> { { "success", false }, { "message", "Group session not found." } };

            var body = JsonUtil.DeserializeObject(bodyText);
            var activeExamId = JsonUtil.Text(body.ContainsKey("examId") ? body["examId"] : body.ContainsKey("exam_id") ? body["exam_id"] : "").Trim();

            var siblingExamIds = new HashSet<string>(_store.State.Exams.Where(item => item.GroupId == groupSession.GroupId).Select(item => item.Id));
            var siblingSessions = _store.State.Sessions.Where(item =>
                siblingExamIds.Contains(item.ExamId) && string.Equals(item.StudentId, groupSession.StudentId, StringComparison.OrdinalIgnoreCase)
            ).ToList();

            var submittedSessions = new List<SessionRecord>();
            foreach (var sibling in siblingSessions)
            {
                if (sibling.Status != "submitted")
                {
                    var siblingBody = string.Equals(sibling.ExamId, activeExamId, StringComparison.OrdinalIgnoreCase) ? bodyText : "{}";
                    SubmitSession(sibling.Id, siblingBody);
                }
                submittedSessions.Add(sibling);
            }

            groupSession.Status = "submitted";
            _store.Save();

            return new Dictionary<string, object> { { "success", true }, { "sessions", submittedSessions } };
        }

        private static Dictionary<string, object> NormalizeAnswers(object value)
        {
            var raw = value as Dictionary<string, object>;
            return raw ?? new Dictionary<string, object>();
        }

        // Display only - the client renders "Opens at ..." from this, but the actual
        // start/resume gate is always the server-computed can_start flag, never a
        // client-side comparison against these dates (this offline app's PCs can't be
        // trusted to have an accurate/untampered clock, same reasoning as the exam
        // countdown timer elsewhere in this codebase).
        private static string FormatLocalDateTime(string isoValue)
        {
            if (string.IsNullOrWhiteSpace(isoValue)) return "an unknown time";
            DateTime parsed;
            if (!DateTime.TryParse(isoValue, null, System.Globalization.DateTimeStyles.RoundtripKind, out parsed)) return isoValue;
            return parsed.ToLocalTime().ToString("MMM d, yyyy h:mm tt");
        }

        private static Dictionary<string, object> PublicExam(ExamRecord exam)
        {
            var questions = exam.Questions ?? new List<QuestionRecord>();
            return new Dictionary<string, object>
            {
                { "id", exam.Id },
                { "title", exam.Title },
                { "subject", exam.Subject },
                { "class_name", exam.ClassName },
                { "duration_seconds", exam.DurationSeconds },
                { "instructions", exam.Instructions },
                { "question_count", questions.Count },
                { "exam_type", ExamTypeLabel(questions) },
                { "start_date", exam.StartsAt ?? "" },
                { "end_date", exam.EndsAt ?? "" },
                { "interface_style", string.IsNullOrWhiteSpace(exam.InterfaceStyle) ? "classic" : exam.InterfaceStyle },
                { "group_id", exam.GroupId ?? "" },
            };
        }

        // Derived locally from the already-synced question list rather than a separate
        // exam_format field from the backend, so this needed no changes to the sync
        // payload/pipeline - it's read-only display metadata, not new data flowing through.
        private static string ExamTypeLabel(List<QuestionRecord> questions)
        {
            var hasObjective = questions.Any(q => !PackageService.IsWrittenType(q.Type));
            var hasWritten = questions.Any(q => PackageService.IsWrittenType(q.Type));
            if (hasObjective && hasWritten) return "Mixed (Objective + Theory)";
            if (hasWritten) return "Theory";
            return "Objective (MCQ)";
        }

        /// <summary>
        /// Same shape as GET /api/exams/{id}, but the question list comes back in THIS
        /// session's own QuestionOrder (set once at creation in StartSession) instead of the
        /// exam's raw stored order - this is what actually delivers "shuffle the questions
        /// for each student" (the checkbox's own label on the web admin): a shuffle applied
        /// once when building the sync package would give every student on this LAN the
        /// exact same order, which defeats the point. The older GET /api/exams/{id} is left
        /// completely unchanged alongside this - a not-yet-updated Student CBT terminal
        /// (mid self-update rollout) keeps working exactly as before, just without a shuffle,
        /// rather than breaking.
        /// </summary>
        internal Dictionary<string, object> SessionExamDetail(string sessionId)
        {
            var session = FindSession(sessionId);
            if (session == null) return new Dictionary<string, object> { { "success", false }, { "message", "Session not found." } };
            var exam = _store.State.Exams.FirstOrDefault(item => item.Id == session.ExamId);
            if (exam == null) return new Dictionary<string, object> { { "success", false }, { "message", "Exam not found." } };
            return new Dictionary<string, object>
            {
                { "success", true },
                { "exam", PublicExam(exam) },
                { "payload", new Dictionary<string, object> { { "questions", OrderedQuestions(exam, session.QuestionOrder) } } }
            };
        }

        // Falls back to the exam's own stored order when there's no recorded order to apply
        // (a session created before this feature existed, or an unshuffled exam, whose
        // QuestionOrder is still the natural id order - see BuildQuestionOrder). Any question
        // the stored order doesn't cover (e.g. added to the exam after this session's order
        // was computed) is appended at the end rather than silently dropped.
        private static List<QuestionRecord> OrderedQuestions(ExamRecord exam, List<string> questionOrder)
        {
            var questions = exam.Questions ?? new List<QuestionRecord>();
            if (questionOrder == null || questionOrder.Count == 0) return questions;
            var byId = questions.ToDictionary(q => q.Id);
            var ordered = new List<QuestionRecord>();
            foreach (var id in questionOrder)
            {
                QuestionRecord question;
                if (byId.TryGetValue(id, out question))
                {
                    ordered.Add(question);
                    byId.Remove(id);
                }
            }
            ordered.AddRange(byId.Values);
            return ordered;
        }

        /// <summary>
        /// Computes a session's question order at creation time. Groups questions that
        /// share a comprehension passage (QuestionGroupRecord.Id) into one unit so they
        /// shuffle together rather than scattering a passage's own sub-questions apart from
        /// each other - the same grouping Django's _question_units does for the online/web
        /// CBT's per-attempt shuffle. When the exam isn't set to shuffle, this still returns
        /// every question id in its exact natural order (units are built by first-seen
        /// position, so concatenating them back is a no-op) - callers never need to branch
        /// on ShuffleQuestions themselves.
        /// </summary>
        internal static List<string> BuildQuestionOrder(ExamRecord exam)
        {
            var units = BuildQuestionUnits(exam);
            if (exam.ShuffleQuestions && units.Count > 1)
            {
                // A fresh Random() per call - not shared/static - would still be fine
                // concurrency-wise (nothing here is shared between calls), but its default
                // seed comes from the system clock, which has enough resolution on many
                // Windows builds (10-15ms) that a whole class clicking "Start Exam" together
                // on an invigilator's "go" could land several students in the same tick and
                // get IDENTICAL seeds - silently handing them the identical "shuffled" order.
                // Seeding from a fresh Guid instead draws from the OS's own RNG, not the
                // clock, so every call is independently seeded regardless of timing.
                var random = new Random(Guid.NewGuid().GetHashCode());
                for (var i = units.Count - 1; i > 0; i--)
                {
                    var j = random.Next(i + 1);
                    var temp = units[i];
                    units[i] = units[j];
                    units[j] = temp;
                }
            }
            var order = new List<string>();
            foreach (var unit in units) order.AddRange(unit);
            return order;
        }

        private static List<List<string>> BuildQuestionUnits(ExamRecord exam)
        {
            var questions = exam.Questions ?? new List<QuestionRecord>();
            var units = new List<List<string>>();
            var unitByGroupId = new Dictionary<string, List<string>>();
            foreach (var question in questions)
            {
                var groupId = question.Group != null ? question.Group.Id : null;
                if (string.IsNullOrWhiteSpace(groupId))
                {
                    units.Add(new List<string> { question.Id });
                    continue;
                }
                List<string> unit;
                if (!unitByGroupId.TryGetValue(groupId, out unit))
                {
                    unit = new List<string>();
                    unitByGroupId[groupId] = unit;
                    units.Add(unit); // reserves this group's position at its first appearance
                }
                unit.Add(question.Id);
            }
            return units;
        }

        private Dictionary<string, object> PackagePayload()
        {
            return new Dictionary<string, object>
            {
                { "success", true },
                { "package_type", "schooldom_cbt_exam_package" },
                { "package_version", 1 },
                { "package_id", _store.State.ActivePackageId ?? "" },
                { "generated_at", _store.State.PackageGeneratedAt ?? "" },
                { "school", SchoolPayload() },
                { "exams", _store.State.Exams },
                { "students", _store.State.Students },
            };
        }

        private Dictionary<string, object> SchoolPayload()
        {
            return new Dictionary<string, object>
            {
                { "name", DisplaySchoolName() },
                { "school_code", _store.State.SchoolCode ?? "" },
            };
        }

        private string DisplaySchoolName()
        {
            return string.IsNullOrWhiteSpace(_store.State.SchoolName) ? "SchoolDom" : _store.State.SchoolName;
        }

        private static void WriteJson(NetworkStream stream, int statusCode, object payload)
        {
            var body = Encoding.UTF8.GetBytes(JsonUtil.Serialize(payload));
            var statusText = statusCode == 200 ? "OK" : statusCode == 404 ? "Not Found" : "Error";
            var header =
                "HTTP/1.1 " + statusCode + " " + statusText + "\r\n" +
                "Content-Type: application/json; charset=utf-8\r\n" +
                "Access-Control-Allow-Origin: *\r\n" +
                "Access-Control-Allow-Headers: Content-Type\r\n" +
                "Access-Control-Allow-Methods: GET,POST,OPTIONS\r\n" +
                "Content-Length: " + body.Length + "\r\n" +
                "Connection: close\r\n\r\n";
            var headerBytes = Encoding.ASCII.GetBytes(header);
            stream.Write(headerBytes, 0, headerBytes.Length);
            stream.Write(body, 0, body.Length);
        }

        /// <summary>
        /// Streams the bundled Student CBT exe (same file StudentAppVersion() reads) as a raw
        /// binary response, for a Student CBT terminal's self-update to download. A 404 here
        /// (file missing/too small) can't normally happen in practice - the client only ever
        /// calls this after /health reported a non-blank student_app_version, which already
        /// confirmed the same file is present and valid - but a stream-only server like this
        /// one has to answer something for every request regardless of how it got here.
        /// </summary>
        private static void WriteStudentAppFile(NetworkStream stream)
        {
            var path = StudentAppBundledPath();
            if (!IsValidStudentAppFile(path))
            {
                WriteJson(stream, 404, new Dictionary<string, object> { { "success", false }, { "message", "No student app build is available on this admin PC." } });
                return;
            }
            var bytes = File.ReadAllBytes(path);
            var header =
                "HTTP/1.1 200 OK\r\n" +
                "Content-Type: application/octet-stream\r\n" +
                "Content-Disposition: attachment; filename=\"" + StudentAppExeFileName + "\"\r\n" +
                "Access-Control-Allow-Origin: *\r\n" +
                "Content-Length: " + bytes.Length + "\r\n" +
                "Connection: close\r\n\r\n";
            var headerBytes = Encoding.ASCII.GetBytes(header);
            stream.Write(headerBytes, 0, headerBytes.Length);
            stream.Write(bytes, 0, bytes.Length);
        }

        // Name/description substrings that mark an adapter as virtual/software rather than a
        // physical wired NIC - Windows reports these as NetworkInterfaceType.Ethernet too, so
        // the type check alone isn't enough to keep VPN clients, hypervisors, etc. out of
        // consideration for the CBT server's LAN address.
        private static readonly string[] VirtualAdapterHints =
        {
            "virtual", "vmware", "virtualbox", "hyper-v", "tap-", "npcap", "loopback",
            "bluetooth", "docker", "wsl", "vpn", "tunnel", "pseudo"
        };

        private static bool LooksVirtual(NetworkInterface adapter)
        {
            var text = ((adapter.Description ?? "") + " " + (adapter.Name ?? "")).ToLowerInvariant();
            return VirtualAdapterHints.Any(hint => text.Contains(hint));
        }

        private static bool IsLinkLocal(IPAddress address)
        {
            var bytes = address.GetAddressBytes();
            return bytes.Length == 4 && bytes[0] == 169 && bytes[1] == 254;
        }

        private static List<Tuple<NetworkInterface, IPAddress>> CandidateAdapters(NetworkInterfaceType[] allowedTypes)
        {
            var candidates = new List<Tuple<NetworkInterface, IPAddress>>();
            foreach (var adapter in NetworkInterface.GetAllNetworkInterfaces())
            {
                if (!allowedTypes.Contains(adapter.NetworkInterfaceType)) continue;
                if (adapter.OperationalStatus != OperationalStatus.Up) continue;
                if (LooksVirtual(adapter)) continue;

                IPInterfaceProperties props;
                try { props = adapter.GetIPProperties(); } catch { continue; }

                foreach (var unicast in props.UnicastAddresses)
                {
                    if (unicast.Address.AddressFamily != AddressFamily.InterNetwork) continue;
                    if (IPAddress.IsLoopback(unicast.Address)) continue;
                    if (IsLinkLocal(unicast.Address)) continue;
                    candidates.Add(Tuple.Create(adapter, unicast.Address));
                }
            }
            return candidates;
        }

        // Multiple qualifying adapters of the same kind up at once (e.g. a USB NIC alongside
        // the built-in one, or two Wi-Fi radios) - prefer whichever actually has a default
        // gateway configured, since that is the one really routing this PC's traffic rather
        // than an isolated/secondary connection. Ties break on the lowest interface index for
        // determinism, and the other candidates found are named in Message so the choice is
        // never a silent guess.
        private static NetworkSelection ChooseFrom(List<Tuple<NetworkInterface, IPAddress>> candidates, string kindLabel)
        {
            if (candidates.Count == 1)
            {
                var only = candidates[0];
                return new NetworkSelection { Success = true, Address = only.Item2, AdapterName = only.Item1.Name };
            }

            var withGateway = candidates.Where(candidate =>
            {
                try { return candidate.Item1.GetIPProperties().GatewayAddresses.Count > 0; }
                catch { return false; }
            }).ToList();
            var pool = withGateway.Count > 0 ? withGateway : candidates;
            var chosen = pool.OrderBy(candidate =>
            {
                try { return candidate.Item1.GetIPProperties().GetIPv4Properties().Index; }
                catch { return int.MaxValue; }
            }).First();

            var others = candidates
                .Where(candidate => !candidate.Item2.Equals(chosen.Item2))
                .Select(candidate => candidate.Item1.Name + " (" + candidate.Item2 + ")")
                .ToArray();
            return new NetworkSelection
            {
                Success = true,
                Address = chosen.Item2,
                AdapterName = chosen.Item1.Name,
                Message = others.Length > 0
                    ? "Multiple " + kindLabel + " adapters detected; using " + chosen.Item1.Name + ". Also found: " + string.Join(", ", others) + "."
                    : null
            };
        }

        /// <summary>
        /// Finds this PC's physical, connected Ethernet adapter and its IPv4 address. This is
        /// what Start() uses by default (PreferredNetworkInterface == "ethernet") - wired LAN
        /// is preferred because an exam hall's CBT traffic shouldn't depend on, or leak onto,
        /// whatever Wi-Fi network the admin PC happens to be joined to. Returns a clear
        /// failure reason instead of ever silently falling back to something else; the admin
        /// can explicitly opt into Wi-Fi via SetPreferredNetworkInterface("wifi") when a room
        /// genuinely has no wired LAN run to it.
        /// </summary>
        public static NetworkSelection DetectEthernet()
        {
            var candidates = CandidateAdapters(new[] { NetworkInterfaceType.Ethernet, NetworkInterfaceType.GigabitEthernet });
            if (candidates.Count == 0)
            {
                var hardwarePresent = NetworkInterface.GetAllNetworkInterfaces().Any(adapter =>
                    (adapter.NetworkInterfaceType == NetworkInterfaceType.Ethernet || adapter.NetworkInterfaceType == NetworkInterfaceType.GigabitEthernet)
                    && !LooksVirtual(adapter));
                var message = hardwarePresent
                    ? "Ethernet is not connected. Plug a LAN cable into this PC and click Restart, or switch to Wi-Fi below."
                    : "No Ethernet adapter was found on this PC. Switch to Wi-Fi below, or plug in a wired connection.";
                return new NetworkSelection { Success = false, Message = message };
            }
            return ChooseFrom(candidates, "Ethernet");
        }

        /// <summary>
        /// Finds this PC's connected Wi-Fi adapter and its IPv4 address. Only ever used when
        /// the admin has explicitly set PreferredNetworkInterface to "wifi" - Start() never
        /// falls back to this automatically just because Ethernet wasn't available.
        /// </summary>
        public static NetworkSelection DetectWifi()
        {
            var candidates = CandidateAdapters(new[] { NetworkInterfaceType.Wireless80211 });
            if (candidates.Count == 0)
            {
                var hardwarePresent = NetworkInterface.GetAllNetworkInterfaces().Any(adapter =>
                    adapter.NetworkInterfaceType == NetworkInterfaceType.Wireless80211 && !LooksVirtual(adapter));
                var message = hardwarePresent
                    ? "Wi-Fi is not connected. Connect this PC to your school's Wi-Fi network and click Restart."
                    : "No Wi-Fi adapter was found on this PC.";
                return new NetworkSelection { Success = false, Message = message };
            }
            return ChooseFrom(candidates, "Wi-Fi");
        }
    }

    public sealed class NetworkSelection
    {
        public bool Success;
        public IPAddress Address;
        public string AdapterName;
        public string Message;
    }
}
