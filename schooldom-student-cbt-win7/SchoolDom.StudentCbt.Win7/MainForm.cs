using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Linq;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace SchoolDom.StudentCbt.Win7
{
    public class MainForm : Form
    {
        private readonly LanClient _client = new LanClient();
        private readonly Timer _timer = new Timer { Interval = 1000 };
        private Panel _root;
        private Label _status;
        private Label _timeLabel;
        private Label _lanLabel;
        private Panel _questionPanel;
        private Dictionary<string, object> _student;
        private Dictionary<string, object> _exam;
        private Dictionary<string, object> _session;
        private List<Dictionary<string, object>> _examChoices = new List<Dictionary<string, object>>();
        private string _studentId;
        private List<Dictionary<string, object>> _questions = new List<Dictionary<string, object>>();
        private Dictionary<string, object> _answers = new Dictionary<string, object>();
        private int _current;
        private bool _examMode;
        // WAEC-style mode only ("Mark for Review") - which question ids the student has
        // flagged to revisit. Unused (and harmless) in classic mode.
        private readonly HashSet<string> _markedForReview = new HashSet<string>();

        // JAMB-style mode only - a shared timer across every subject in the exam's
        // ExamGroup, with live tab-switching between them. _exam/_session/_questions/
        // _answers/_current remain "whichever subject's tab is active right now"; these
        // dictionaries are where every OTHER subject's state is parked while its tab isn't
        // showing (see SwitchJambSubject). Unused (and harmless) outside jamb mode.
        private bool _jambMode;
        private string _jambGroupId = "";
        private string _jambGroupSessionId = "";
        private List<string> _jambExamOrder = new List<string>();
        private readonly Dictionary<string, Dictionary<string, object>> _jambExamByExamId = new Dictionary<string, Dictionary<string, object>>();
        private readonly Dictionary<string, Dictionary<string, object>> _jambSessionByExamId = new Dictionary<string, Dictionary<string, object>>();
        private readonly Dictionary<string, List<Dictionary<string, object>>> _jambQuestionsByExamId = new Dictionary<string, List<Dictionary<string, object>>>();
        private readonly Dictionary<string, Dictionary<string, object>> _jambAnswersByExamId = new Dictionary<string, Dictionary<string, object>>();
        private readonly Dictionary<string, int> _jambCurrentByExamId = new Dictionary<string, int>();
        private bool _submitting;
        private bool _calculatorOpen;
        private bool _dialogOpen;
        private LocalSettingsData _localSettings;
        // Only true while the Student ID login screen is showing - gates the hidden
        // Ctrl+Shift+S safety-valve hotkey so it can't fire mid-exam or on any other screen.
        private bool _onStudentLoginScreen;
        // Tracks which screen invoked the Settings PIN gate, so Cancel returns there
        // instead of always re-running discovery (which would be wrong once already connected).
        private bool _settingsCameFromLogin;

        // Path for local answer backup — survives LAN disconnects
        private static readonly string _backupDir = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
            "SchoolDom", "StudentCbt", "answers");
        private string _answerBackupPath;
        private DateTime? _offlineSince;
        private bool _pendingAutoSubmit;
        private int _lastSaveSecond = -1;
        // Guards against TimerTick firing again (every second) while a
        // previous SaveAnswers call is still in flight on the background
        // task below - without it, a slow/degraded LAN link would pile up
        // concurrent POSTs instead of just skipping a tick.
        private bool _saveInFlight;
        private WebBrowser _questionWebView;

        // Server-anchored countdown: the admin LAN server's clock is the only source of truth
        // for how much time is left (it is what produced session.EndsAt in the first place).
        // We re-seed _serverRemainingSeconds from every response that carries one and tick it
        // down locally with Environment.TickCount, a monotonic counter that keeps advancing at
        // a steady rate no matter what the student's system clock/timezone is set to. This is
        // deliberately NOT DateTime.Now/UtcNow - comparing session.EndsAt (stamped using the
        // ADMIN PC's clock) against THIS PC's wall clock is what let two machines with different
        // clocks disagree about how much time was left.
        private int? _serverRemainingSeconds;
        private int _serverSyncTickCount;

        // Fallback for when no server-timed response has ever arrived (e.g. the admin
        // LAN server is still on an old build that doesn't send time_remaining_seconds).
        // The OLD fallback compared session.EndsAt (a wall-clock timestamp stamped by the
        // ADMIN PC) against this PC's own DateTime.UtcNow - if the two machines' clocks
        // disagree by any real amount (a dead CMOS battery on an old Win7 exam station is
        // enough on its own), that subtraction produces nonsense like "42211:39:01"
        // instead of a real countdown. This anchors the fallback to a purely local,
        // monotonic clock instead: how many seconds of exam duration are left, counted
        // down from Environment.TickCount at the moment the exam actually started on
        // THIS machine - no wall clock, no other PC's clock, involved at all.
        private int _localExamStartTick;
        private int _localExamDurationSeconds;

        public MainForm()
        {
            Text = "SchoolDom Student CBT v" + Application.ProductVersion;
            Width = 1120;
            Height = 740;
            MinimumSize = new Size(960, 620);
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Palette.Background;
            Font = new Font("Segoe UI", 10);
            // Every screen in this app is rebuilt from scratch at runtime with explicit
            // pixel Left/Top/Width/Height (there's no Designer-generated
            // InitializeComponent(), which is what AutoScaleMode.Font is actually meant to
            // scale). Applying Font-based auto-scale on top of that scales dynamically-added
            // controls inconsistently at non-100% DPI - e.g. a fixed-height header docked to
            // the top can end up taller/shorter on screen than the content layout code
            // (which computes positions from ClientSize) assumed, so the two disagree and
            // the header overlaps content that should be below it. None keeps every pixel
            // value we already compute self-consistent regardless of DPI; text still renders
            // at the correct physical size on its own since Windows scales font points, not
            // WinForms' AutoScale layer.
            AutoScaleMode = AutoScaleMode.None;
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            KeyPreview = true;

            _timer.Tick += TimerTick;
            FormClosing += MainFormClosing;
            Deactivate += MainFormDeactivate;
            KeyDown += MainFormKeyDown;
            Load += MainFormLoad;

            _localSettings = LocalSettingsStore.Load();
            _root = new Panel { Dock = DockStyle.Fill };
            Controls.Add(_root);
            ShowConnecting();
        }

        private void MainFormLoad(object sender, EventArgs e)
        {
            // TaskScheduler.FromCurrentSynchronizationContext() (used by BeginDiscovery below,
            // same idiom as PrefetchQuestionImages) needs a live WinForms sync context, which
            // isn't installed yet inside the constructor - Load is the earliest safe place.
            BeginDiscovery();
        }

        private Panel BuildHeroPanel(string tagline)
        {
            var hero = new Panel { Dock = DockStyle.Left, Width = 390, BackColor = Palette.Navy };
            hero.Controls.Add(Label("SchoolDom", 38, 44, 22, true, 280, Color.White));
            hero.Controls.Add(Label("Student CBT", 40, 88, 12, false, 240, Palette.SoftText));
            hero.Controls.Add(Label(tagline, 40, 180, 15, false, 290, Color.White));
            return hero;
        }

        private void ShowConnecting()
        {
            _onStudentLoginScreen = false;
            _examMode = false;
            _submitting = false;
            TopMost = false;
            FormBorderStyle = FormBorderStyle.Sizable;
            WindowState = FormWindowState.Normal;
            _timer.Stop();
            _root.Controls.Clear();

            var hero = BuildHeroPanel("Connecting to the exam room network...");
            var content = new Panel { Dock = DockStyle.Fill, BackColor = Palette.Background };
            var card = Card(0, 0, 560, 200);
            Action centerCard = () =>
            {
                card.Left = Math.Max(24, (content.ClientSize.Width - card.Width) / 2);
                card.Top = Math.Max(24, (content.ClientSize.Height - card.Height) / 2);
            };
            content.Resize += (s, e) => centerCard();
            content.Controls.Add(card);
            card.Controls.Add(Label("Connecting...", 34, 30, 20, true, 420, Palette.Text));
            card.Controls.Add(Label("Looking for the SchoolDom admin server on this network. This is automatic - no setup is needed.", 36, 76, 10, false, 480, Palette.Muted));

            _root.Controls.Add(content);
            _root.Controls.Add(hero);
            centerCard();
        }

        // Runs LAN discovery on a background thread and returns to the UI thread via the
        // same Task.Factory.StartNew(...).ContinueWith(..., TaskScheduler.FromCurrentSynchronizationContext())
        // idiom already used by PrefetchQuestionImages - kept identical rather than
        // introducing a second threading pattern into this codebase.
        private void BeginDiscovery()
        {
            ShowConnecting();

            Task.Factory.StartNew(() =>
            {
                Dictionary<string, object> health = null;
                if (!string.IsNullOrWhiteSpace(_localSettings.LastLanServerUrl))
                {
                    try
                    {
                        _client.BaseUrl = _localSettings.LastLanServerUrl;
                        health = _client.Health();
                        TryApplyLanUpdate(health);
                        return health;
                    }
                    catch
                    {
                        // Last-known server didn't answer - fall through to a full broadcast.
                    }
                }
                _client.Discover();
                // Best-effort only - Discover() already succeeded and that's what matters for
                // getting the student to the login screen; a settings-PIN sync hiccup here
                // just means this terminal keeps whatever PIN it already has.
                try { health = _client.Health(); } catch { }
                TryApplyLanUpdate(health);
                return health;
            })
            .ContinueWith(t =>
            {
                if (t.IsFaulted)
                {
                    var message = t.Exception != null ? t.Exception.GetBaseException().Message : "No LAN server found.";
                    ShowDiscoveryFailed(message);
                    return;
                }
                _localSettings.LastLanServerUrl = _client.BaseUrl;
                AdoptServerSettingsPin(t.Result);
                LocalSettingsStore.Save(_localSettings);
                ShowStudentIdLogin();
            }, TaskScheduler.FromCurrentSynchronizationContext());
        }

        /// <summary>
        /// When the admin has configured a shared "Student Settings PIN" on the Admin Sync
        /// LAN server (AppState.StudentSettingsPinHash), every terminal silently adopts it
        /// here on each connect/reconnect - this is what lets the admin set the PIN once
        /// centrally instead of visiting every student PC, and lets a later PIN change on
        /// the server propagate automatically. A terminal talking to a server that hasn't
        /// configured one (an empty hash) keeps whatever it already has locally, including
        /// nothing yet - which still falls through to ShowSettingsSetupFirstTime() exactly
        /// as before this feature existed.
        /// </summary>
        private void AdoptServerSettingsPin(Dictionary<string, object> health)
        {
            if (health == null || !health.ContainsKey("settings_pin_hash")) return;
            var serverHash = JsonUtil.Text(health["settings_pin_hash"]).Trim();
            if (string.IsNullOrWhiteSpace(serverHash)) return;
            if (string.Equals(serverHash, _localSettings.SettingsPinHash, StringComparison.OrdinalIgnoreCase)) return;
            _localSettings.SettingsPinHash = serverHash;
        }

        /// <summary>
        /// One-shot check against the same /health response BeginDiscovery already fetched -
        /// no extra round-trip for the check itself. Runs on BeginDiscovery's own background
        /// thread (never the UI thread), strictly before the login screen ever appears, and
        /// never again after that - this is the one and only moment it's safe to replace this
        /// terminal's own exe. If the admin's bundled build (LanServerService.StudentAppVersion
        /// on the admin side) is newer than this one, downloads it and relaunches into it
        /// instead of ever reaching the login screen this launch. Every failure (no update
        /// offered, bad download, can't write the new file, no permission in this install
        /// location) is swallowed and this launch just proceeds on its current version - there
        /// is no admin standing at an unattended exam-hall kiosk to show an error to, and the
        /// existing manual "Install Student App" flow on the admin side still works as a
        /// fallback regardless of whether this ever succeeds.
        ///
        /// CRITICAL: every distinct version is attempted at most ONCE, ever, recorded to disk
        /// BEFORE the download/relaunch even starts. A station installed via the full Inno
        /// Setup installer runs from Program Files, which a non-elevated process normally
        /// cannot overwrite - the relaunch script's "copy" step then silently fails, but it
        /// unconditionally relaunches the (unchanged, still-old) exe regardless. Without this
        /// guard, that relaunched process sees the exact same "update available" on its own
        /// next startup and tries again - forever, every ~2 seconds (the script's own wait),
        /// which looks exactly like constant freezing/restarting and is worse than never
        /// having this feature at all. This shipped without that guard initially and a school
        /// hit precisely this; the fix caps it at one silent, safe attempt per version.
        /// </summary>
        private void TryApplyLanUpdate(Dictionary<string, object> health)
        {
            try
            {
                if (health == null) return;
                var latestVersion = JsonUtil.Text(health.ContainsKey("student_app_version") ? health["student_app_version"] : null);
                var downloadPath = JsonUtil.Text(health.ContainsKey("student_app_download_path") ? health["student_app_download_path"] : null);
                if (string.IsNullOrWhiteSpace(latestVersion) || string.IsNullOrWhiteSpace(downloadPath)) return;
                if (!IsNewerVersion(latestVersion, Application.ProductVersion)) return;

                // Checked first and deliberately NOT recorded as an "attempt" below - a
                // station installed via the full Inno Setup installer runs from Program
                // Files, which a non-elevated process normally can't write to at all. Catching
                // that here means never downloading anything or touching the per-version cap
                // for a station that can never succeed anyway (cheap enough to just recheck
                // every launch, so it starts working immediately if an admin ever fixes the
                // folder's permissions or reinstalls it somewhere writable).
                var installDir = Path.GetDirectoryName(Application.ExecutablePath) ?? "";
                if (!CanWriteToDirectory(installDir)) return;

                if (string.Equals(_localSettings.LastAttemptedLanUpdateVersion, latestVersion, StringComparison.OrdinalIgnoreCase)) return;

                // Persisted immediately, before anything that can fail - this is what makes
                // the one-attempt cap hold even if the process is about to Environment.Exit
                // or crash partway through, not just on a clean failure this method itself
                // catches below.
                _localSettings.LastAttemptedLanUpdateVersion = latestVersion;
                LocalSettingsStore.Save(_localSettings);

                var tempDir = Path.Combine(Path.GetTempPath(), "SchoolDomStudentCbtUpdate");
                Directory.CreateDirectory(tempDir);
                var downloadedPath = Path.Combine(tempDir, "SchoolDomStudentCBT-Win7." + latestVersion + ".exe");
                _client.DownloadFile(downloadPath, downloadedPath);
                if (!IsValidExe(downloadedPath)) return;

                // A portable exe can't overwrite itself while running (the same file-lock
                // "Access is denied" the admin installer hit earlier - see MoveFile failures
                // in Inno Setup). A tiny helper script that waits for this process to exit,
                // copies the new build over this one's own path, and relaunches it sidesteps
                // that entirely - this process just needs to be gone before the copy runs.
                var currentExePath = Application.ExecutablePath;
                var scriptPath = Path.Combine(tempDir, "apply-update.cmd");
                // Retries the copy itself a few times (this process' own exe file can take a
                // moment to actually release after Environment.Exit, same class of transient
                // file-lock timing issue the admin installer needs "Try Again" clicks for) -
                // separate from and in addition to the outer per-version attempt cap above,
                // which is what actually prevents a real ACL failure from looping forever.
                // Whatever happens, this always relaunches at the end: on success that's the
                // new build, on failure it's just the unchanged old one starting normally.
                var scriptContent =
                    "@echo off\r\n" +
                    "setlocal\r\n" +
                    "set RETRIES=5\r\n" +
                    ":retry\r\n" +
                    "ping -n 2 127.0.0.1 >nul\r\n" +
                    "copy /y \"" + downloadedPath + "\" \"" + currentExePath + "\" >nul\r\n" +
                    "if errorlevel 1 (\r\n" +
                    "  set /a RETRIES-=1\r\n" +
                    "  if %RETRIES% gtr 0 goto retry\r\n" +
                    ")\r\n" +
                    "start \"\" \"" + currentExePath + "\"\r\n" +
                    "del \"%~f0\"\r\n";
                File.WriteAllText(scriptPath, scriptContent);

                Process.Start(new ProcessStartInfo("cmd.exe", "/c \"" + scriptPath + "\"")
                {
                    WindowStyle = ProcessWindowStyle.Hidden,
                    CreateNoWindow = true,
                    UseShellExecute = true
                });
                Environment.Exit(0);
            }
            catch
            {
                // Best-effort - see summary above.
            }
        }

        private static bool IsNewerVersion(string latest, string current)
        {
            try
            {
                return new Version(NormalizeVersionString(latest)) > new Version(NormalizeVersionString(current));
            }
            catch
            {
                return string.Compare(latest ?? "", current ?? "", StringComparison.OrdinalIgnoreCase) > 0;
            }
        }

        private static bool CanWriteToDirectory(string directory)
        {
            if (string.IsNullOrWhiteSpace(directory)) return false;
            try
            {
                var probePath = Path.Combine(directory, ".schooldom_write_test_" + Guid.NewGuid().ToString("N") + ".tmp");
                File.WriteAllBytes(probePath, new byte[] { 0 });
                File.Delete(probePath);
                return true;
            }
            catch
            {
                return false;
            }
        }

        private static string NormalizeVersionString(string value)
        {
            var parts = ((value ?? "0.0.0").TrimStart('v', 'V').Trim()).Split('.');
            var major = parts.Length > 0 ? parts[0] : "0";
            var minor = parts.Length > 1 ? parts[1] : "0";
            var patch = parts.Length > 2 ? parts[2] : "0";
            return major + "." + minor + "." + patch;
        }

        // Same 512KB-and-MZ-header check the admin app's own InstallStudentApp uses to trust
        // a downloaded student build before launching it.
        private static bool IsValidExe(string path)
        {
            if (string.IsNullOrWhiteSpace(path) || !File.Exists(path)) return false;
            if (new FileInfo(path).Length < 512 * 1024) return false;
            using (var stream = File.OpenRead(path))
            {
                if (stream.Length < 2) return false;
                return stream.ReadByte() == 'M' && stream.ReadByte() == 'Z';
            }
        }

        private void ShowDiscoveryFailed(string message)
        {
            _onStudentLoginScreen = false;
            _root.Controls.Clear();

            var hero = BuildHeroPanel("Could not reach the admin server automatically.");
            var content = new Panel { Dock = DockStyle.Fill, BackColor = Palette.Background };
            var card = Card(0, 0, 560, 260);
            Action centerCard = () =>
            {
                card.Left = Math.Max(24, (content.ClientSize.Width - card.Width) / 2);
                card.Top = Math.Max(24, (content.ClientSize.Height - card.Height) / 2);
            };
            content.Resize += (s, e) => centerCard();
            content.Controls.Add(card);
            card.Controls.Add(Label("Connection Problem", 34, 30, 20, true, 420, Palette.Text));
            card.Controls.Add(Label(string.IsNullOrWhiteSpace(message) ? "No LAN server was found on this network." : message, 36, 76, 10, false, 480, Palette.Coral));
            card.Controls.Add(Label("Ask your school administrator for help.", 36, 130, 10, false, 480, Palette.Muted));

            var retry = PrimaryButton("Retry", 36, 180, 150);
            retry.Click += (s, e) => BeginDiscovery();
            card.Controls.Add(retry);

            // Only screen where the Settings icon is ever visible - students never see it
            // once the app is connected, but an administrator needs a way in when it isn't.
            var settings = IconButton("⚙", 0, 20, 42, "Settings");
            Action positionSettings = () => { settings.Left = Math.Max(24, content.ClientSize.Width - 24 - settings.Width); };
            content.Resize += (s, e) => positionSettings();
            settings.Click += (s, e) => { _settingsCameFromLogin = false; ShowSettingsGate(); };
            content.Controls.Add(settings);
            positionSettings();

            _root.Controls.Add(content);
            _root.Controls.Add(hero);
            centerCard();
        }

        private void CancelSettings()
        {
            if (_settingsCameFromLogin) ShowStudentIdLogin(); else BeginDiscovery();
        }

        private void ShowSettingsGate()
        {
            if (string.IsNullOrWhiteSpace(_localSettings.SettingsPinHash))
                ShowSettingsSetupFirstTime();
            else
                ShowSettingsPinEntry();
        }

        private void ShowSettingsSetupFirstTime()
        {
            _onStudentLoginScreen = false;
            _root.Controls.Clear();
            var content = new Panel { Dock = DockStyle.Fill, BackColor = Palette.Background };
            var card = Card(0, 0, 460, 360);
            Action centerCard = () =>
            {
                card.Left = Math.Max(24, (content.ClientSize.Width - card.Width) / 2);
                card.Top = Math.Max(24, (content.ClientSize.Height - card.Height) / 2);
            };
            content.Resize += (s, e) => centerCard();
            content.Controls.Add(card);

            card.Controls.Add(Label("Set Up Settings PIN", 32, 28, 16, true, 380, Palette.Text));
            card.Controls.Add(Label("This PIN protects the connection settings on this PC. Only your school administrator should know it.", 34, 62, 9, false, 400, Palette.Muted));

            var pin = Field(card, "New PIN", "", 34, 150, true);
            ApplyNumbersOnly(pin);
            var confirm = Field(card, "Confirm PIN", "", 34, 230, true);
            ApplyNumbersOnly(confirm);
            var status = Label("", 34, 274, 9, false, 380, Palette.Coral);
            card.Controls.Add(status);

            var cancel = SecondaryButton("Cancel", 34, 300, 130);
            cancel.Click += (s, e) => CancelSettings();
            card.Controls.Add(cancel);

            var save = PrimaryButton("Save PIN", 174, 300, 170);
            save.Click += (s, e) =>
            {
                var newPin = pin.Text.Trim();
                if (newPin.Length < 4) { status.Text = "PIN must be at least 4 digits."; return; }
                if (newPin != confirm.Text.Trim()) { status.Text = "PINs do not match."; return; }
                _localSettings.SettingsPinHash = LocalSettingsStore.HashPin(newPin);
                LocalSettingsStore.Save(_localSettings);
                ShowSettingsScreen();
            };
            card.Controls.Add(save);

            _root.Controls.Add(content);
            centerCard();
        }

        private void ShowSettingsPinEntry()
        {
            _onStudentLoginScreen = false;
            _root.Controls.Clear();
            var content = new Panel { Dock = DockStyle.Fill, BackColor = Palette.Background };
            var card = Card(0, 0, 420, 270);
            Action centerCard = () =>
            {
                card.Left = Math.Max(24, (content.ClientSize.Width - card.Width) / 2);
                card.Top = Math.Max(24, (content.ClientSize.Height - card.Height) / 2);
            };
            content.Resize += (s, e) => centerCard();
            content.Controls.Add(card);

            card.Controls.Add(Label("Admin Settings", 32, 26, 16, true, 340, Palette.Text));
            card.Controls.Add(Label("Enter the settings PIN to continue.", 34, 58, 9, false, 340, Palette.Muted));

            var pin = Field(card, "Settings PIN", "", 34, 130, true);
            ApplyNumbersOnly(pin);
            var status = Label("", 34, 178, 9, false, 340, Palette.Coral);
            card.Controls.Add(status);

            var cancel = SecondaryButton("Cancel", 34, 206, 130);
            cancel.Click += (s, e) => CancelSettings();
            card.Controls.Add(cancel);

            var unlock = PrimaryButton("Unlock", 174, 206, 170);
            Action tryUnlock = () =>
            {
                if (LocalSettingsStore.HashPin(pin.Text.Trim()) == _localSettings.SettingsPinHash)
                {
                    ShowSettingsScreen();
                }
                else
                {
                    status.Text = "Incorrect PIN.";
                    pin.Text = "";
                    pin.Focus();
                }
            };
            unlock.Click += (s, e) => tryUnlock();
            pin.KeyDown += (s, e) => { if (e.KeyCode == Keys.Enter) { e.SuppressKeyPress = true; tryUnlock(); } };
            card.Controls.Add(unlock);

            _root.Controls.Add(content);
            centerCard();
            pin.Focus();
        }

        private void ShowSettingsScreen()
        {
            _onStudentLoginScreen = false;
            _root.Controls.Clear();

            var hero = BuildHeroPanel("Admin settings - not visible to students.");
            var content = new Panel { Dock = DockStyle.Fill, BackColor = Palette.Background };
            var card = Card(0, 0, 560, 460);
            Action centerCard = () =>
            {
                card.Left = Math.Max(24, (content.ClientSize.Width - card.Width) / 2);
                card.Top = Math.Max(24, (content.ClientSize.Height - card.Height) / 2);
            };
            content.Resize += (s, e) => centerCard();
            content.Controls.Add(card);
            card.Controls.Add(Label("Connection Settings", 34, 30, 20, true, 420, Palette.Text));
            card.Controls.Add(Label("Configure the LAN server manually if automatic discovery did not work.", 36, 76, 10, false, 480, Palette.Muted));

            var server = Field(card, "LAN Server", _client.BaseUrl ?? "", 36, 150, false);
            server.Width = 500;
            var token = Field(card, "Network Token (optional)", _client.DiscoveryToken ?? "", 36, 230, false);
            token.Width = 500;
            var status = Label("", 36, 426, 10, false, 490, Palette.Muted);
            card.Controls.Add(status);

            var findLan = SecondaryButton("Find LAN", 36, 310, 150);
            findLan.Click += (s, e) =>
            {
                try
                {
                    _client.DiscoveryToken = token.Text.Trim();
                    status.Text = "Searching for admin LAN server...";
                    status.ForeColor = Palette.Muted;
                    status.Refresh();
                    server.Text = _client.Discover();
                    status.Text = "Found: " + server.Text;
                    status.ForeColor = Palette.Green;
                }
                catch (Exception ex)
                {
                    status.Text = "Could not find LAN server automatically.";
                    status.ForeColor = Palette.Coral;
                    MessageBox.Show(ex.Message, "LAN discovery failed");
                }
            };
            card.Controls.Add(findLan);

            var changePin = SecondaryButton("Change Settings PIN", 200, 310, 190);
            changePin.Click += (s, e) => ShowChangeSettingsPin();
            card.Controls.Add(changePin);

            var saveAndContinue = PrimaryButton("Save & Continue", 36, 370, 190);
            saveAndContinue.Click += (s, e) =>
            {
                try
                {
                    if (string.IsNullOrWhiteSpace(server.Text))
                    {
                        status.Text = "Enter a LAN server address, or use Find LAN.";
                        status.ForeColor = Palette.Coral;
                        return;
                    }
                    _client.DiscoveryToken = token.Text.Trim();
                    _client.BaseUrl = server.Text.Trim().TrimEnd('/');
                    status.Text = "Checking connection...";
                    status.ForeColor = Palette.Muted;
                    status.Refresh();
                    _client.Health();
                    _localSettings.LastLanServerUrl = _client.BaseUrl;
                    LocalSettingsStore.Save(_localSettings);
                    ShowStudentIdLogin();
                }
                catch (Exception ex)
                {
                    status.Text = "Could not connect to that server.";
                    status.ForeColor = Palette.Coral;
                    MessageBox.Show(ex.Message, "Connection failed");
                }
            };
            card.Controls.Add(saveAndContinue);

            var back = SecondaryButton("Back", 236, 370, 130);
            back.Click += (s, e) => CancelSettings();
            card.Controls.Add(back);

            _root.Controls.Add(content);
            _root.Controls.Add(hero);
            centerCard();
        }

        private void ShowChangeSettingsPin()
        {
            _onStudentLoginScreen = false;
            _root.Controls.Clear();
            var content = new Panel { Dock = DockStyle.Fill, BackColor = Palette.Background };
            var card = Card(0, 0, 460, 440);
            Action centerCard = () =>
            {
                card.Left = Math.Max(24, (content.ClientSize.Width - card.Width) / 2);
                card.Top = Math.Max(24, (content.ClientSize.Height - card.Height) / 2);
            };
            content.Resize += (s, e) => centerCard();
            content.Controls.Add(card);

            card.Controls.Add(Label("Change Settings PIN", 32, 28, 16, true, 380, Palette.Text));
            card.Controls.Add(Label("Enter the current PIN, then choose a new one.", 34, 62, 9, false, 400, Palette.Muted));

            var current = Field(card, "Current PIN", "", 34, 130, true);
            ApplyNumbersOnly(current);
            var pin = Field(card, "New PIN", "", 34, 210, true);
            ApplyNumbersOnly(pin);
            var confirm = Field(card, "Confirm New PIN", "", 34, 290, true);
            ApplyNumbersOnly(confirm);
            var status = Label("", 34, 334, 9, false, 380, Palette.Coral);
            card.Controls.Add(status);

            var cancel = SecondaryButton("Cancel", 34, 380, 130);
            cancel.Click += (s, e) => ShowSettingsScreen();
            card.Controls.Add(cancel);

            var save = PrimaryButton("Save", 174, 380, 170);
            save.Click += (s, e) =>
            {
                if (LocalSettingsStore.HashPin(current.Text.Trim()) != _localSettings.SettingsPinHash)
                {
                    status.Text = "Current PIN is incorrect.";
                    return;
                }
                var newPin = pin.Text.Trim();
                if (newPin.Length < 4) { status.Text = "New PIN must be at least 4 digits."; return; }
                if (newPin != confirm.Text.Trim()) { status.Text = "New PINs do not match."; return; }
                _localSettings.SettingsPinHash = LocalSettingsStore.HashPin(newPin);
                LocalSettingsStore.Save(_localSettings);
                MessageBox.Show("Settings PIN updated.", "Saved");
                ShowSettingsScreen();
            };
            card.Controls.Add(save);

            _root.Controls.Add(content);
            centerCard();
        }

        private void ShowStudentIdLogin()
        {
            _examMode = false;
            _submitting = false;
            TopMost = false;
            FormBorderStyle = FormBorderStyle.Sizable;
            WindowState = FormWindowState.Normal;
            _timer.Stop();
            _root.Controls.Clear();
            _onStudentLoginScreen = true;

            var hero = BuildHeroPanel("Enter your Student ID to see the exams assigned to your class.");
            var content = new Panel { Dock = DockStyle.Fill, BackColor = Palette.Background };
            var card = Card(0, 0, 560, 300);
            Action centerCard = () =>
            {
                card.Left = Math.Max(24, (content.ClientSize.Width - card.Width) / 2);
                card.Top = Math.Max(24, (content.ClientSize.Height - card.Height) / 2);
            };
            content.Resize += (s, e) => centerCard();
            content.Controls.Add(card);
            card.Controls.Add(Label("Exam Login", 34, 30, 20, true, 420, Palette.Text));
            card.Controls.Add(Label("Connected. No PIN is needed - just enter your Student ID.", 36, 76, 10, false, 480, Palette.Muted));

            var studentId = Field(card, "Student ID", "", 36, 150, false);
            studentId.Width = 300;
            _status = Label("", 36, 266, 10, false, 490, Palette.Muted);
            card.Controls.Add(_status);

            var start = PrimaryButton("Log In", 36, 210, 150);
            Action doLogin = () =>
            {
                try
                {
                    SetStatus("Checking Student ID...", Palette.Muted);
                    var login = _client.Login(studentId.Text);
                    if (!Convert.ToBoolean(login.ContainsKey("success") ? login["success"] : false))
                    {
                        SetStatus("", Palette.Muted);
                        MessageBox.Show(JsonUtil.Text(login.ContainsKey("message") ? login["message"] : "Login failed."), "Login failed");
                        return;
                    }
                    _student = login["student"] as Dictionary<string, object>;
                    _studentId = studentId.Text.Trim();
                    // The admin LAN server never auto-starts a session on login - the student
                    // always sees the Available Exams screen first and explicitly picks one.
                    var choices = JsonUtil.List(login.ContainsKey("exams") ? login["exams"] : null)
                        .Select(item => item as Dictionary<string, object>)
                        .Where(item => item != null)
                        .ToList();
                    if (!choices.Any())
                    {
                        SetStatus("", Palette.Muted);
                        MessageBox.Show("No exams are currently assigned to your class.", "No exams");
                        return;
                    }
                    ShowExamSelection(choices);
                }
                catch (Exception ex)
                {
                    SetStatus("Could not log in.", Palette.Coral);
                    MessageBox.Show(ex.Message, "Login failed");
                }
            };
            start.Click += (s, e) => doLogin();
            studentId.KeyDown += (s, e) => { if (e.KeyCode == Keys.Enter) { e.SuppressKeyPress = true; doLogin(); } };
            card.Controls.Add(start);

            _root.Controls.Add(content);
            _root.Controls.Add(hero);
            centerCard();
            studentId.Focus();
        }

        private void ShowExamSelection(List<Dictionary<string, object>> exams)
        {
            _onStudentLoginScreen = false;
            _examChoices = exams;
            _examMode = false;
            _timer.Stop();
            _root.Controls.Clear();

            var header = new Panel { Dock = DockStyle.Top, Height = 84, BackColor = Palette.Navy };
            header.Controls.Add(Label("Available Exams", 28, 18, 18, true, 420, Color.White));
            header.Controls.Add(Label(exams.Count + " exam(s) available for you to take.", 30, 52, 10, false, 520, Palette.SoftText));
            var signOut = SecondaryButton("Sign Out", Math.Max(700, Math.Max(960, ClientSize.Width) - 160), 22, 130);
            signOut.Click += (s, e) => ShowStudentIdLogin();
            header.Controls.Add(signOut);
            _root.Controls.Add(header);

            var content = new Panel { Dock = DockStyle.Fill, BackColor = Palette.Background, AutoScroll = true };
            const int columnWidth = 820;
            var column = new Panel { Left = 0, Top = 0, Width = columnWidth, BackColor = Color.Transparent };
            Action centerColumn = () => { column.Left = Math.Max(24, (content.ClientSize.Width - column.Width) / 2); };
            content.Resize += (s, e) => centerColumn();

            // Verified by screen capture: a card placed too close under the header (e.g. y=32)
            // still rendered visibly clipped at the top on this exact layout even though the
            // math says it shouldn't overlap - 90px of clearance is the smallest gap that
            // reliably rendered the full card in testing.
            var y = 90;
            const int profileCardWidth = 290;
            const int profileBadgeWidth = 242;
            const int profileBadgeHeight = 136;
            const int profileButtonHeight = 40;
            const int profileCardHeight = profileBadgeHeight + profileButtonHeight + 16;
            var profileCard = Card(0, y, profileCardWidth, profileCardHeight);
            var profileBadgeTop = (profileCardHeight - profileBadgeHeight - profileButtonHeight) / 2;
            profileCard.Controls.Add(CreateLargeStudentBadge((profileCardWidth - profileBadgeWidth) / 2, profileBadgeTop));
            var viewProfileBtn = SecondaryButton("View Full Profile", (profileCardWidth - profileBadgeWidth) / 2, profileBadgeTop + profileBadgeHeight + 8, profileBadgeWidth);
            viewProfileBtn.Height = 32;
            viewProfileBtn.Click += (s, e) => ShowStudentProfileDialog();
            profileCard.Controls.Add(viewProfileBtn);
            column.Controls.Add(profileCard);
            y += profileCard.Height + 28;

            column.Controls.Add(Label("Select an exam to begin", 0, y, 13, true, columnWidth, Palette.Text));
            y += 32;

            foreach (var exam in exams)
            {
                var status = Value(exam, "status", "Status");
                // The server (LanServerService.ComputeAvailability) is the sole authority on
                // whether an exam can be started - the client never recomputes this from
                // start_date/end_date itself, consistent with this app's server-anchored-clock
                // philosophy (see the _serverRemainingSeconds field comments below).
                var canStart = Convert.ToBoolean(Raw(exam, "can_start", "CanStart") ?? false);
                var isInProgress = string.Equals(status, "In Progress", StringComparison.OrdinalIgnoreCase);
                var isScheduled = string.Equals(status, "Scheduled", StringComparison.OrdinalIgnoreCase);
                var isEnded = string.Equals(status, "Ended", StringComparison.OrdinalIgnoreCase);

                var card = Card(0, y, columnWidth, 148);
                card.Controls.Add(Label(Value(exam, "title", "Title"), 24, 16, 14, true, 480, Palette.Text));

                var pillText = isScheduled ? "Not Yet Available" : isEnded ? "Closed" : string.IsNullOrWhiteSpace(status) ? "Not Started" : status;
                var pillColor = isInProgress ? Palette.Green : isScheduled ? Palette.Amber : isEnded ? Palette.Coral : Palette.Muted;
                var pillBackColor = isInProgress ? Palette.GreenSoft : isScheduled ? Palette.AmberSoft : isEnded ? Palette.CoralSoft : Palette.LightButton;
                var statusPill = Label(pillText, 0, 20, 9, true, 160, pillColor);
                statusPill.BackColor = pillBackColor;
                statusPill.Padding = new Padding(10, 4, 10, 4);
                statusPill.Left = columnWidth - 24 - statusPill.PreferredSize.Width;
                card.Controls.Add(statusPill);

                var className = Value(exam, "class_name", "ClassName");
                var examType = Value(exam, "exam_type", "ExamType");
                var metaLine1 = "Subject: " + (string.IsNullOrWhiteSpace(Value(exam, "subject", "Subject")) ? "-" : Value(exam, "subject", "Subject"))
                    + (string.IsNullOrWhiteSpace(className) ? "" : "   ·   Class: " + className)
                    + (string.IsNullOrWhiteSpace(examType) ? "" : "   ·   Type: " + examType);
                card.Controls.Add(Label(metaLine1, 24, 54, 10, false, columnWidth - 48, Palette.Muted));

                var minutes = Math.Max(1, JsonUtil.Int(Raw(exam, "duration_seconds", "DurationSeconds"), 3600) / 60);
                var questionCount = JsonUtil.Int(Raw(exam, "question_count", "QuestionCount"), 0);
                var metaLine2 = "Duration: " + minutes + " minute(s)   ·   Questions: " + questionCount;
                if (isScheduled)
                {
                    var startDate = Value(exam, "start_date", "StartDate");
                    if (!string.IsNullOrWhiteSpace(startDate)) metaLine2 += "   ·   Opens " + FormatLocalDateTime(startDate);
                }
                card.Controls.Add(Label(metaLine2, 24, 78, 10, false, columnWidth - 48, Palette.Muted));

                var startBtn = PrimaryButton(isInProgress ? "Resume Exam" : "Start Exam", columnWidth - 24 - 170, 96, 170);
                startBtn.Enabled = canStart;
                var selected = exam;
                startBtn.Click += (s, e) => StartSelectedExam(selected);
                card.Controls.Add(startBtn);

                column.Controls.Add(card);
                y += card.Height + 20;
            }

            column.Height = y + 24;
            content.Controls.Add(column);
            centerColumn();
            _root.Controls.Add(content);
            // Defensive: make sure the panel never opens pre-scrolled away from the top.
            BeginInvoke((MethodInvoker)(() => content.AutoScrollPosition = new Point(0, 0)));
        }

        private void StartSelectedExam(Dictionary<string, object> exam)
        {
            var started = _client.StartSession(_studentId, Value(exam, "id", "Id"));
            if (!Convert.ToBoolean(started.ContainsKey("success") ? started["success"] : false))
            {
                MessageBox.Show(JsonUtil.Text(started.ContainsKey("message") ? started["message"] : "Could not start exam."), "Start failed");
                if (_examChoices.Any()) ShowExamSelection(_examChoices); else ShowStudentIdLogin();
                return;
            }
            _exam = started["exam"] as Dictionary<string, object>;
            _session = started["session"] as Dictionary<string, object>;
            SyncServerTimer(started);
            ShowInstructions();
        }

        private void ShowInstructions()
        {
            _onStudentLoginScreen = false;
            LoadExamDetail();
            _root.Controls.Clear();
            var header = new Panel { Dock = DockStyle.Top, Height = 84, BackColor = Palette.Navy };
            header.Controls.Add(Label(Value(_exam, "title", "Title"), 28, 18, 18, true, 620, Color.White));
            header.Controls.Add(Label("Review the exam details below, then start when you're ready.", 30, 52, 10, false, 620, Palette.SoftText));
            _root.Controls.Add(header);

            var content = new Panel { Dock = DockStyle.Fill, BackColor = Palette.Background, AutoScroll = true };
            const int cardWidth = 820;
            // Same header+AutoScroll-content+card-near-top structure as ShowExamSelection,
            // which was verified by screen capture to render clipped at 24px clearance under
            // the header despite the layout math looking correct - matching its 90px minimum.
            var card = Card(0, 90, cardWidth, 10);
            Action centerCard = () => { card.Left = Math.Max(24, (content.ClientSize.Width - card.Width) / 2); };
            content.Resize += (s, e) => centerCard();

            var y = 24;
            card.Controls.Add(Label("Your Details", 28, y, 11, true, 300, Palette.Muted));
            y += 26;
            const int profileBadgeWidth = 242;
            card.Controls.Add(CreateLargeStudentBadge(28, y));
            var viewProfileBtn = SecondaryButton("View Full Profile", 28, y + 136 + 8, profileBadgeWidth);
            viewProfileBtn.Height = 32;
            viewProfileBtn.Click += (s, e) => ShowStudentProfileDialog();
            card.Controls.Add(viewProfileBtn);
            var profileBottom = y + 136 + 8 + viewProfileBtn.Height;

            var metaLeft = 28 + profileBadgeWidth + 48;
            var metaTop = y + 4;
            card.Controls.Add(Label("Exam Details", metaLeft, metaTop, 11, true, 300, Palette.Muted));
            metaTop += 26;
            var minutes = Math.Max(1, JsonUtil.Int(Raw(_exam, "duration_seconds", "DurationSeconds"), 3600) / 60);
            var examType = Value(_exam, "exam_type", "ExamType");
            var examDetailLines = new[]
            {
                "Subject: " + (string.IsNullOrWhiteSpace(Value(_exam, "subject", "Subject")) ? "-" : Value(_exam, "subject", "Subject")),
                string.IsNullOrWhiteSpace(examType) ? null : "Type: " + examType,
                "Duration: " + minutes + " minute(s)",
                "Questions: " + _questions.Count,
            };
            foreach (var line in examDetailLines)
            {
                if (line == null) continue;
                card.Controls.Add(Label(line, metaLeft, metaTop, 10, false, cardWidth - metaLeft - 28, Palette.Text));
                metaTop += 24;
            }

            y = Math.Max(profileBottom, metaTop) + 20;
            card.Controls.Add(new Panel { Left = 28, Top = y, Width = cardWidth - 56, Height = 1, BackColor = Palette.Border });
            y += 20;

            card.Controls.Add(Label("Instructions", 28, y, 14, true, 680, Palette.Text));
            y += 30;
            var instructionsText = Value(_exam, "instructions", "Instructions");
            var instructions = new TextBox
            {
                Left = 28,
                Top = y,
                Width = cardWidth - 56,
                Height = 170,
                Multiline = true,
                ReadOnly = true,
                ScrollBars = ScrollBars.Vertical,
                Text = string.IsNullOrWhiteSpace(instructionsText) ? "No special instructions." : HtmlToPlainText(instructionsText),
                Font = new Font("Segoe UI", 11),
                BorderStyle = BorderStyle.FixedSingle
            };
            card.Controls.Add(instructions);
            y += instructions.Height + 20;

            var warningColor = Color.FromArgb(150, 84, 0);
            var warning = new Panel { Left = 28, Top = y, Width = cardWidth - 56, Height = 48, BackColor = Color.FromArgb(255, 243, 224) };
            warning.Controls.Add(Label(
                "⚠ Once you click Start Exam, the timer begins immediately and cannot be paused. Make sure you are ready before continuing.",
                14, 8, 9, true, warning.Width - 28, warningColor));
            card.Controls.Add(warning);
            y += warning.Height + 24;

            var back = SecondaryButton("Back", 28, y, 140);
            back.Click += (s, e) => { if (_examChoices.Any()) ShowExamSelection(_examChoices); else ShowStudentIdLogin(); };
            card.Controls.Add(back);
            var startExamBtn = PrimaryButton("Start Exam", cardWidth - 28 - 170, y, 170);
            startExamBtn.Click += (s, e) =>
            {
                var isJambGroup = Value(_exam, "interface_style", "InterfaceStyle") == "jamb"
                    && !string.IsNullOrWhiteSpace(Value(_exam, "group_id", "GroupId"));
                if (isJambGroup) EnterJambExamMode(); else EnterExamMode();
            };
            card.Controls.Add(startExamBtn);
            var prefetchStatus = Label("Preparing exam materials...", cardWidth - 28 - 170 - 270, y + 13, 9, false, 260, Palette.Muted);
            prefetchStatus.TextAlign = ContentAlignment.MiddleRight;
            prefetchStatus.Visible = false;
            card.Controls.Add(prefetchStatus);
            y += 42 + 24;

            card.Height = y;
            content.Controls.Add(card);
            centerCard();
            _root.Controls.Add(content);

            // Question images fetch fastest the first time they're needed - get
            // that fetch (and the local caching) out of the way now, while the
            // student is still reading (untimed), instead of during the timed
            // exam. Never blocks Start for more than a few seconds: an image
            // that isn't cached yet just falls back to its live URL, same as
            // before this fix existed.
            var prefetchSettled = false;
            Action finishPrefetch = () =>
            {
                if (prefetchSettled) return;
                prefetchSettled = true;
                startExamBtn.Enabled = true;
                prefetchStatus.Visible = false;
            };
            var prefetchSafetyTimer = new Timer { Interval = 8000 };
            prefetchSafetyTimer.Tick += (s, e) => { prefetchSafetyTimer.Stop(); prefetchSafetyTimer.Dispose(); finishPrefetch(); };
            startExamBtn.Enabled = false;
            prefetchStatus.Visible = true;
            prefetchSafetyTimer.Start();
            PrefetchQuestionImages(() => { prefetchSafetyTimer.Stop(); prefetchSafetyTimer.Dispose(); finishPrefetch(); });
        }

        private void LoadExamDetail()
        {
            // Session-scoped, not exam-scoped: this is what actually gives each student
            // their own question order when the exam is set to shuffle (the admin computes
            // it once per session, at StartSession) - the plain exam-id endpoint would hand
            // back the same raw order to everyone on the LAN. _session is already set by the
            // time this runs (StartSelectedExam sets it right before calling ShowInstructions,
            // which is this method's only caller).
            var detail = _client.SessionExamDetail(Value(_session, "id", "Id"));
            var payload = detail.ContainsKey("payload") ? detail["payload"] as Dictionary<string, object> : null;
            _questions = JsonUtil.List(payload != null && payload.ContainsKey("questions") ? payload["questions"] : null)
                .Select(item => item as Dictionary<string, object>)
                .Where(item => item != null)
                .ToList();
            var answers = Raw(_session, "answers", "Answers") as Dictionary<string, object>;
            _answers = answers ?? new Dictionary<string, object>();
            if (!_questions.Any()) throw new InvalidOperationException("This exam has no questions.");
        }

        private static readonly Regex ImgSrcRegex = new Regex("<img[^>]+src=[\"']([^\"']+)[\"']", RegexOptions.IgnoreCase | RegexOptions.Compiled);

        private static string ImageCacheDir
        {
            get
            {
                var dir = Path.Combine(Path.GetTempPath(), "SchoolDomStudentCbt", "ImageCache");
                Directory.CreateDirectory(dir);
                return dir;
            }
        }

        private static string CachePathForImageUrl(string url)
        {
            using (var md5 = MD5.Create())
            {
                var hash = md5.ComputeHash(Encoding.UTF8.GetBytes(url));
                var hex = BitConverter.ToString(hash).Replace("-", "").ToLowerInvariant();
                string ext;
                try { ext = Path.GetExtension(new Uri(url).AbsolutePath); }
                catch { ext = ""; }
                if (string.IsNullOrEmpty(ext) || ext.Length > 5) ext = ".img";
                return Path.Combine(ImageCacheDir, hex + ext);
            }
        }

        // question.image / group.image arrive as inline data: URLs (they're synced/embedded
        // this way specifically so they don't need a live network fetch on the student PC -
        // see PrefetchQuestionImages). But the WebBrowser control's embedded Trident engine
        // defaults to an old IE compatibility mode that caps how long a data: URI in an <img
        // src> can be (roughly 32KB) - past that it just renders as a broken image icon with
        // no error. Writing it to the same on-disk cache used for prefetched images and
        // pointing at that with a file:// URL sidesteps the cap entirely, same as those.
        private static string LocalizeDataImage(string dataUrl)
        {
            if (string.IsNullOrWhiteSpace(dataUrl) || !dataUrl.StartsWith("data:image/", StringComparison.OrdinalIgnoreCase))
                return dataUrl;
            try
            {
                var comma = dataUrl.IndexOf(',');
                if (comma < 0) return dataUrl;
                var path = CachePathForImageUrl(dataUrl);
                if (!File.Exists(path))
                {
                    var bytes = Convert.FromBase64String(dataUrl.Substring(comma + 1));
                    File.WriteAllBytes(path, bytes);
                }
                return new Uri(path).AbsoluteUri;
            }
            catch
            {
                return dataUrl;
            }
        }

        private static void CollectImageUrls(string html, HashSet<string> urls)
        {
            if (string.IsNullOrWhiteSpace(html)) return;
            foreach (Match m in ImgSrcRegex.Matches(html))
                urls.Add(m.Groups[1].Value);
        }

        // Only rewrites a src if it's actually cached on disk - an image whose
        // download failed or hasn't finished yet is left pointing at its
        // original (slower, but still working) live URL rather than a
        // file:// path that doesn't exist.
        private static string RewriteImageUrlsToLocalCache(string html)
        {
            if (string.IsNullOrWhiteSpace(html)) return html;
            return ImgSrcRegex.Replace(html, m =>
            {
                var url = m.Groups[1].Value;
                var cachedPath = CachePathForImageUrl(url);
                if (!File.Exists(cachedPath)) return m.Value;
                return m.Value.Replace(url, new Uri(cachedPath).AbsoluteUri);
            });
        }

        private static void SetValue(Dictionary<string, object> item, string value, params string[] keys)
        {
            if (item == null) return;
            foreach (var key in keys)
            {
                if (item.ContainsKey(key)) { item[key] = value; return; }
            }
        }

        /// <summary>
        /// Downloads every question/passage image up front, while the student is
        /// still on the untimed Instructions screen, and rewrites each &lt;img&gt;
        /// src to the local cached copy. Without this, an image was fetched live
        /// by the embedded browser control the instant a question was first shown
        /// - and again on every revisit, since RenderQuestion tears down and
        /// rebuilds the WebBrowser control on every Next/Previous/jump click - so
        /// the picture visibly "popped in" late every single time.
        ///
        /// Runs on a background thread and never blocks exam start for long: an
        /// image not yet cached when the student clicks Start just falls back to
        /// its original live URL for that one view (no worse than before), while
        /// everything else benefits from what's already cached by then.
        /// </summary>
        private void PrefetchQuestionImages(Action onDone)
        {
            var urls = new HashSet<string>();
            foreach (var question in _questions)
            {
                CollectImageUrls(Value(question, "text", "Text"), urls);
                var group = Raw(question, "group", "Group") as Dictionary<string, object>;
                if (group != null) CollectImageUrls(Value(group, "passage_text", "PassageText"), urls);
            }
            if (!urls.Any())
            {
                onDone?.Invoke();
                return;
            }

            Task.Factory.StartNew(() =>
            {
                foreach (var url in urls)
                {
                    try
                    {
                        var path = CachePathForImageUrl(url);
                        if (File.Exists(path)) continue;
                        using (var client = new WebClient())
                        {
                            client.Headers.Add(HttpRequestHeader.UserAgent, "SchoolDomStudentCbt");
                            client.DownloadFile(url, path);
                        }
                    }
                    catch
                    {
                        // Leave this one uncached - RenderQuestion's HTML will still
                        // point at the live URL and load it the slow way, same as before.
                    }
                }
            }).ContinueWith(_ =>
            {
                foreach (var question in _questions)
                {
                    SetValue(question, RewriteImageUrlsToLocalCache(Value(question, "text", "Text")), "text", "Text");
                    var group = Raw(question, "group", "Group") as Dictionary<string, object>;
                    if (group != null)
                        SetValue(group, RewriteImageUrlsToLocalCache(Value(group, "passage_text", "PassageText")), "passage_text", "PassageText");
                }
                onDone?.Invoke();
            }, TaskScheduler.FromCurrentSynchronizationContext());
        }

        private void SaveAnswersLocally()
        {
            if (string.IsNullOrWhiteSpace(_answerBackupPath) || _answers == null) return;
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(_answerBackupPath));
                File.WriteAllText(_answerBackupPath, JsonUtil.Serialize(_answers));
            }
            catch { }
        }

        private void RestoreAnswersFromBackup()
        {
            if (string.IsNullOrWhiteSpace(_answerBackupPath) || !File.Exists(_answerBackupPath)) return;
            try
            {
                var json = File.ReadAllText(_answerBackupPath);
                var restored = JsonUtil.Object(json);
                if (restored != null && restored.Count > 0 && (_answers == null || _answers.Count == 0))
                    _answers = restored;
            }
            catch { }
        }

        private void EnterExamMode()
        {
            _jambMode = false;
            // Reset ends_at to now + duration so instruction-reading time doesn't eat into exam time
            try
            {
                var began = _client.BeginExam(Value(_session, "id", "Id"));
                if (began.ContainsKey("session") && began["session"] is Dictionary<string, object> updatedSession)
                    _session = updatedSession;
                SyncServerTimer(began);
            }
            catch { }

            _localExamStartTick = Environment.TickCount;
            _localExamDurationSeconds = Math.Max(60, JsonUtil.Int(Raw(_exam, "duration_seconds", "DurationSeconds"), 3600));

            _examMode = true;
            _current = 0;
            var sessionId = Value(_session, "id", "Id");
            _answerBackupPath = Path.Combine(_backupDir, sessionId + ".json");
            RestoreAnswersFromBackup();
            _offlineSince = null;
            _pendingAutoSubmit = false;
            _lastSaveSecond = -1;
            _markedForReview.Clear();
            TopMost = true;
            FormBorderStyle = FormBorderStyle.None;
            WindowState = FormWindowState.Maximized;
            _timer.Start();
            // A normal "jamb"-styled exam with no group never reaches this method at all -
            // the Start Exam button above routes it to EnterJambExamMode() instead. This
            // branch is only hit for "jamb" as a defensive fallback (e.g. a malformed/
            // standalone jamb exam with no group_id), where classic is the safest render.
            if (Value(_exam, "interface_style", "InterfaceStyle") == "waec") ShowWaecExam();
            else ShowExam();
        }

        private void ShowExam()
        {
            _root.Controls.Clear();
            _questionPanel = null;
            _questionWebView = null;
            var header = new Panel { Dock = DockStyle.Top, Height = 82, BackColor = Palette.Navy };
            var headerWidth = Math.Max(960, ClientSize.Width);
            header.Controls.Add(Label(Value(_exam, "title", "Title"), 22, 14, 16, true, Math.Max(420, headerWidth - 560), Color.White));
            var calcTop = SecondaryButton("Calculator", Math.Max(520, headerWidth - 350), 20, 126);
            calcTop.Click += (s, e) => ShowCalculator();
            header.Controls.Add(calcTop);
            // Was previously always null (and UpdateLanLabel's null-guard made every call a
            // silent no-op) - a disconnected student now keeps working with no forced
            // submission (see TimerTick), so they need some visible sign that's actually
            // happening rather than wondering whether anything is wrong. Starts as a neutral
            // "Connected" placeholder; the very next autosave tick (at most ~1s away) corrects
            // it via MarkLanConnected/MarkLanDisconnected if that's not actually true right now.
            _lanLabel = Label("LAN: Connected", 22, 46, 9, false, Math.Max(420, headerWidth - 560), Palette.SoftText);
            header.Controls.Add(_lanLabel);
            _timeLabel = Label(TimeText(), Math.Max(748, headerWidth - 210), 28, 12, true, 200, Color.White);
            header.Controls.Add(_timeLabel);
            _root.Controls.Add(header);

            var content = new Panel { Dock = DockStyle.Fill, BackColor = Palette.Background };
            var availableWidth = Math.Max(960, ClientSize.Width);
            var availableHeight = Math.Max(620, ClientSize.Height - header.Height);
            var sideWidth = 286;
            var gap = 24;
            var mainWidth = Math.Min(820, availableWidth - sideWidth - gap - 96);
            // Same header + card-near-top structure as ShowExamSelection/ShowInstructions,
            // which needed 90px of clearance under the header to render without clipping -
            // reserve the same here and take the extra height back out of the card so it
            // doesn't overflow past the bottom of the window.
            var top = 90;
            var cardHeight = Math.Max(520, availableHeight - top - 40);
            var totalWidth = sideWidth + gap + mainWidth;
            var left = Math.Max(24, (availableWidth - totalWidth) / 2);
            var side = Card(left, top, sideWidth, cardHeight);
            var main = Card(left + sideWidth + gap, top, mainWidth, cardHeight);
            content.Controls.Add(side);
            content.Controls.Add(main);
            _root.Controls.Add(content);

            const int studentBadgeWidth = 242;
            side.Controls.Add(CreateLargeStudentBadge((sideWidth - studentBadgeWidth) / 2, 42));
            side.Controls.Add(Label("Questions", 18, 190, 11, true, 230, Palette.Text));
            var questionNav = new Panel { Left = 18, Top = 228, Width = 242, Height = Math.Max(230, cardHeight - 332), AutoScroll = true, BorderStyle = BorderStyle.None };
            for (var i = 0; i < _questions.Count; i++)
            {
                var index = i;
                var button = new Button
                {
                    Text = (i + 1).ToString(),
                    Left = (i % 5) * 46,
                    Top = (i / 5) * 40,
                    Width = 40,
                    Height = 34,
                    FlatStyle = FlatStyle.Flat,
                    BackColor = _answers.ContainsKey(QuestionId(_questions[i], i)) ? Palette.GreenSoft : Palette.LightButton,
                    ForeColor = Palette.Text,
                    Font = new Font("Segoe UI", 9, FontStyle.Bold),
                    TextAlign = ContentAlignment.MiddleCenter
                };
                if (i == _current) { button.BackColor = Palette.Blue; button.ForeColor = Color.White; }
                button.Click += (s, e) => { SaveCurrentAnswer(main); _current = index; ShowExam(); };
                questionNav.Controls.Add(button);
            }
            side.Controls.Add(questionNav);

            var submit = PrimaryButton("Submit Exam", 18, cardHeight - 66, 242);
            submit.Click += (s, e) => SubmitExam();
            side.Controls.Add(submit);

            RenderQuestion(main);
        }

        private void RenderQuestion(Panel main)
        {
            _questionPanel = main;
            var question = _questions[_current];
            var body = new Panel { Left = 0, Top = 0, Width = main.Width, Height = main.Height - 82, AutoScroll = true, BackColor = Color.White };
            var footer = new Panel { Left = 0, Top = main.Height - 82, Width = main.Width, Height = 80, BackColor = Color.White };
            main.Controls.Add(body);
            main.Controls.Add(footer);

            var innerWidth = main.Width - 64;
            body.Controls.Add(Label("Question " + (_current + 1) + " of " + _questions.Count, 32, 24, 10, true, 260, Palette.Muted));

            var passageGroup = Raw(question, "group", "Group") as Dictionary<string, object>;
            var passageTitle = passageGroup != null ? Value(passageGroup, "title", "Title") : "";
            var passageText = passageGroup != null ? Value(passageGroup, "passage_text", "PassageText") : "";
            var passageImage = LocalizeDataImage(passageGroup != null ? Value(passageGroup, "image", "Image") : "");
            var questionText = Value(question, "text", "Text");
            var questionImage = LocalizeDataImage(Value(question, "image", "Image"));

            // A short one-line question and a full comprehension passage need very
            // different amounts of space. webViewInitialHeight is just a placeholder for
            // the instant before the embedded browser finishes laying out real content
            // (DocumentCompleted below) - it must NOT also be used as a floor on the real
            // measured height, or every question reserves this much room regardless of how
            // short it actually is (that was the cause of the large gap before questions).
            const int webViewInitialHeight = 90;
            const int minQuestionAreaHeight = 40;
            _questionWebView = new WebBrowser
            {
                Left = 32,
                Top = 58,
                Width = innerWidth,
                Height = webViewInitialHeight,
                ScrollBarsEnabled = false,
                AllowNavigation = false,
                WebBrowserShortcutsEnabled = false,
                IsWebBrowserContextMenuEnabled = false,
                BackColor = Color.White
            };
            body.Controls.Add(_questionWebView);

            var type = Value(question, "type", "Type").ToLowerInvariant();
            var options = JsonUtil.List(Raw(question, "options", "Options")).Select(JsonUtil.Text).Where(x => x.Length > 0).ToList();
            var isFreeText = type == "essay" || type == "theory" || type == "fill_blank" || type == "fill_in_the_blank" || !options.Any();
            var answerAreaHeight = isFreeText ? 230 : Math.Max(60, options.Count * 56 + 20);

            var answerContainer = new Panel { Left = 0, Top = 58 + webViewInitialHeight + 16, Width = main.Width, Height = answerAreaHeight, BackColor = Color.White };
            body.Controls.Add(answerContainer);

            if (isFreeText)
            {
                var answer = new TextBox
                {
                    Left = 32,
                    Top = 0,
                    Width = innerWidth,
                    Height = 190,
                    Multiline = true,
                    ScrollBars = ScrollBars.Vertical,
                    Tag = "answer",
                    Font = ReadableExamFont(12, false),
                    ForeColor = Palette.Text,
                    BackColor = Color.White
                };
                object saved;
                if (_answers.TryGetValue(QuestionId(question, _current), out saved)) answer.Text = JsonUtil.Text(saved);
                answerContainer.Controls.Add(answer);
            }
            else
            {
                for (var i = 0; i < options.Count; i++)
                {
                    var option = new RadioButton
                    {
                        Left = 38,
                        Top = i * 56,
                        Width = innerWidth - 8,
                        Height = 54,
                        Text = ((char)('A' + i)) + ". " + NormalizeMathTextPlain(options[i]),
                        Tag = "answer:" + i,
                        Font = ReadableExamFont(12, false),
                        ForeColor = Palette.Text,
                        BackColor = Color.White,
                        UseCompatibleTextRendering = true,
                        Enabled = true
                    };
                    object saved;
                    option.Checked = _answers.TryGetValue(QuestionId(question, _current), out saved) && JsonUtil.Text(saved) == i.ToString();
                    option.CheckedChanged += (s, e) => SaveCurrentAnswer(main);
                    answerContainer.Controls.Add(option);
                }
            }

            _questionWebView.DocumentCompleted += (s, e) =>
            {
                try
                {
                    if (_questionWebView.Document?.Body != null)
                    {
                        var loadedHeight = Math.Max(minQuestionAreaHeight, _questionWebView.Document.Body.ScrollRectangle.Height + 24);
                        _questionWebView.Height = loadedHeight;
                        answerContainer.Top = 58 + loadedHeight + 16;
                    }
                }
                catch { }
            };
            _questionWebView.DocumentText = BuildQuestionHtml(passageTitle, passageText, passageImage, questionText, questionImage);

            var prev = SecondaryButton("Previous", 32, 18, 120);
            prev.Enabled = _current > 0;
            prev.Click += (s, e) => { SaveCurrentAnswer(main); _current--; ShowExam(); };
            footer.Controls.Add(prev);
            var next = PrimaryButton(_current == _questions.Count - 1 ? "Review" : "Next", main.Width - 164, 18, 120);
            next.Click += (s, e) => { SaveCurrentAnswer(main); if (_current < _questions.Count - 1) _current++; ShowExam(); };
            footer.Controls.Add(next);
        }

        // Parallel to ShowExam()/RenderQuestion() above, not a modification of them, so the
        // classic flow keeps zero regression risk. Reuses the same underlying session/timer/
        // answer state (_session, _answers, _current, _questions, TimerTick, SaveCurrentAnswer,
        // BuildQuestionHtml) since a WAEC-style exam is still exactly one Exam/one session,
        // just re-skinned with a WAEC-like header, a Simulation badge, a three-state
        // (Answered / Not Answered / Marked for Review) question grid, and boxed option rows.
        private void ShowWaecExam()
        {
            _root.Controls.Clear();
            _questionPanel = null;
            _questionWebView = null;
            var headerWidth = Math.Max(960, ClientSize.Width);
            var header = new Panel { Dock = DockStyle.Top, Height = 108, BackColor = Palette.Navy };
            header.Controls.Add(Label("THE WEST AFRICAN EXAMINATIONS COUNCIL", 22, 8, 13, true, Math.Max(420, headerWidth - 560), Color.White));
            header.Controls.Add(Label("COMPUTER-BASED TEST", 22, 32, 10, false, Math.Max(420, headerWidth - 560), Palette.SoftText));
            header.Controls.Add(Label(Value(_exam, "title", "Title") + "   \u2014   " + Value(_exam, "subject", "Subject"), 22, 54, 10, false, Math.Max(420, headerWidth - 560), Palette.SoftText));
            var simBadge = new Panel { Left = 22, Top = 78, Width = 440, Height = 22, BackColor = Palette.Coral };
            simBadge.Controls.Add(new Label
            {
                Text = "SIMULATION \u2014 NOT AN OFFICIAL WAEC PLATFORM",
                Dock = DockStyle.Fill,
                TextAlign = ContentAlignment.MiddleCenter,
                ForeColor = Color.White,
                Font = new Font("Segoe UI", 8.5f, FontStyle.Bold),
                UseCompatibleTextRendering = true
            });
            header.Controls.Add(simBadge);
            var calcTop = SecondaryButton("Calculator", Math.Max(520, headerWidth - 350), 14, 126);
            calcTop.Click += (s, e) => ShowCalculator();
            header.Controls.Add(calcTop);
            _lanLabel = Label("LAN: Connected", Math.Max(520, headerWidth - 350), 60, 9, false, 260, Palette.SoftText);
            header.Controls.Add(_lanLabel);
            _timeLabel = Label(TimeText(), Math.Max(748, headerWidth - 210), 16, 14, true, 200, Color.White);
            header.Controls.Add(_timeLabel);
            _root.Controls.Add(header);

            var content = new Panel { Dock = DockStyle.Fill, BackColor = Palette.Background };
            var availableWidth = Math.Max(960, ClientSize.Width);
            var availableHeight = Math.Max(620, ClientSize.Height - header.Height);
            var sideWidth = 300;
            var gap = 24;
            var mainWidth = Math.Min(820, availableWidth - sideWidth - gap - 96);
            var top = 90;
            var cardHeight = Math.Max(560, availableHeight - top - 40);
            var totalWidth = sideWidth + gap + mainWidth;
            var left = Math.Max(24, (availableWidth - totalWidth) / 2);
            var side = Card(left, top, sideWidth, cardHeight);
            var main = Card(left + sideWidth + gap, top, mainWidth, cardHeight);
            content.Controls.Add(side);
            content.Controls.Add(main);
            _root.Controls.Add(content);

            const int studentBadgeWidth = 242;
            side.Controls.Add(CreateLargeStudentBadge((sideWidth - studentBadgeWidth) / 2, 20));
            var legendTop = 166;
            side.Controls.Add(Label("Legend", 18, legendTop, 10, true, 260, Palette.Muted));
            legendTop += 22;
            Action<string, Color, Color> legendRow = (text, back, border) =>
            {
                var swatch = new Panel { Left = 18, Top = legendTop + 2, Width = 18, Height = 18, BackColor = back, BorderStyle = BorderStyle.FixedSingle };
                side.Controls.Add(swatch);
                side.Controls.Add(Label(text, 42, legendTop, 9, false, 230, Palette.Text));
                legendTop += 24;
            };
            legendRow("Answered", Palette.GreenSoft, Palette.Green);
            legendRow("Not Answered", Palette.LightButton, Palette.Border);
            legendRow("Marked for Review", Palette.AmberSoft, Palette.Amber);
            legendTop += 6;

            side.Controls.Add(Label("Questions", 18, legendTop, 11, true, 260, Palette.Text));
            legendTop += 24;
            var navTop = legendTop;
            var questionNav = new Panel { Left = 18, Top = navTop, Width = 264, Height = Math.Max(170, cardHeight - navTop - 118), AutoScroll = true, BorderStyle = BorderStyle.None };
            for (var i = 0; i < _questions.Count; i++)
            {
                var index = i;
                var qid = QuestionId(_questions[i], i);
                var marked = _markedForReview.Contains(qid);
                var answered = _answers.ContainsKey(qid);
                var button = new Button
                {
                    Text = (i + 1).ToString(),
                    Left = (i % 5) * 50,
                    Top = (i / 5) * 42,
                    Width = 44,
                    Height = 36,
                    FlatStyle = FlatStyle.Flat,
                    BackColor = marked ? Palette.AmberSoft : (answered ? Palette.GreenSoft : Palette.LightButton),
                    ForeColor = Palette.Text,
                    Font = new Font("Segoe UI", 9, FontStyle.Bold),
                    TextAlign = ContentAlignment.MiddleCenter
                };
                button.FlatAppearance.BorderColor = marked ? Palette.Amber : Palette.Border;
                if (i == _current) { button.BackColor = Palette.Blue; button.ForeColor = Color.White; button.FlatAppearance.BorderColor = Palette.Blue; }
                button.Click += (s, e) => { SaveCurrentAnswer(main); _current = index; ShowWaecExam(); };
                questionNav.Controls.Add(button);
            }
            side.Controls.Add(questionNav);

            var reviewBtn = SecondaryButton("REVIEW MARKED", 18, navTop + questionNav.Height + 8, 264);
            reviewBtn.Click += (s, e) =>
            {
                SaveCurrentAnswer(main);
                if (_markedForReview.Count == 0) { MessageBox.Show(this, "No questions are marked for review.", "Review Marked"); return; }
                for (var i = 0; i < _questions.Count; i++)
                {
                    if (_markedForReview.Contains(QuestionId(_questions[i], i))) { _current = i; break; }
                }
                ShowWaecExam();
            };
            side.Controls.Add(reviewBtn);

            var submit = PrimaryButton("Submit Exam", 18, cardHeight - 58, 264);
            submit.Click += (s, e) => SubmitExam();
            side.Controls.Add(submit);

            RenderWaecQuestion(main);
        }

        private void RenderWaecQuestion(Panel main)
        {
            _questionPanel = main;
            var question = _questions[_current];
            var qid = QuestionId(question, _current);
            var body = new Panel { Left = 0, Top = 0, Width = main.Width, Height = main.Height - 82, AutoScroll = true, BackColor = Color.White };
            var footer = new Panel { Left = 0, Top = main.Height - 82, Width = main.Width, Height = 80, BackColor = Color.White };
            main.Controls.Add(body);
            main.Controls.Add(footer);

            var innerWidth = main.Width - 64;
            body.Controls.Add(Label("QUESTION " + (_current + 1) + " OF " + _questions.Count, 32, 24, 10, true, 400, Palette.Muted));
            var markToggle = new CheckBox
            {
                Text = "Mark for Review",
                Left = main.Width - 32 - 180,
                Top = 20,
                Width = 180,
                Height = 26,
                Appearance = Appearance.Button,
                FlatStyle = FlatStyle.Flat,
                Checked = _markedForReview.Contains(qid),
                BackColor = _markedForReview.Contains(qid) ? Palette.AmberSoft : Palette.LightButton,
                ForeColor = Palette.Amber,
                Font = new Font("Segoe UI", 9, FontStyle.Bold),
                TextAlign = ContentAlignment.MiddleCenter
            };
            markToggle.FlatAppearance.BorderColor = Palette.Amber;
            markToggle.CheckedChanged += (s, e) =>
            {
                if (markToggle.Checked) _markedForReview.Add(qid); else _markedForReview.Remove(qid);
                markToggle.BackColor = markToggle.Checked ? Palette.AmberSoft : Palette.LightButton;
            };
            body.Controls.Add(markToggle);

            var passageGroup = Raw(question, "group", "Group") as Dictionary<string, object>;
            var passageTitle = passageGroup != null ? Value(passageGroup, "title", "Title") : "";
            var passageText = passageGroup != null ? Value(passageGroup, "passage_text", "PassageText") : "";
            var passageImage = LocalizeDataImage(passageGroup != null ? Value(passageGroup, "image", "Image") : "");
            var questionText = Value(question, "text", "Text");
            var questionImage = LocalizeDataImage(Value(question, "image", "Image"));

            const int webViewInitialHeight = 90;
            const int minQuestionAreaHeight = 40;
            _questionWebView = new WebBrowser
            {
                Left = 32,
                Top = 58,
                Width = innerWidth,
                Height = webViewInitialHeight,
                ScrollBarsEnabled = false,
                AllowNavigation = false,
                WebBrowserShortcutsEnabled = false,
                IsWebBrowserContextMenuEnabled = false,
                BackColor = Color.White
            };
            body.Controls.Add(_questionWebView);

            var type = Value(question, "type", "Type").ToLowerInvariant();
            var options = JsonUtil.List(Raw(question, "options", "Options")).Select(JsonUtil.Text).Where(x => x.Length > 0).ToList();
            var isFreeText = type == "essay" || type == "theory" || type == "fill_blank" || type == "fill_in_the_blank" || !options.Any();
            var answerAreaHeight = isFreeText ? 230 : Math.Max(70, options.Count * 60 + 20);

            var answerContainer = new Panel { Left = 0, Top = 58 + webViewInitialHeight + 16, Width = main.Width, Height = answerAreaHeight, BackColor = Color.White };
            body.Controls.Add(answerContainer);

            if (isFreeText)
            {
                var answer = new TextBox
                {
                    Left = 32,
                    Top = 0,
                    Width = innerWidth,
                    Height = 190,
                    Multiline = true,
                    ScrollBars = ScrollBars.Vertical,
                    Tag = "answer",
                    Font = ReadableExamFont(12, false),
                    ForeColor = Palette.Text,
                    BackColor = Color.White
                };
                object saved;
                if (_answers.TryGetValue(qid, out saved)) answer.Text = JsonUtil.Text(saved);
                answerContainer.Controls.Add(answer);
            }
            else
            {
                for (var i = 0; i < options.Count; i++)
                {
                    var optionBox = new Panel
                    {
                        Left = 32,
                        Top = i * 60,
                        Width = innerWidth - 8,
                        Height = 52,
                        BackColor = Color.White,
                        BorderStyle = BorderStyle.FixedSingle
                    };
                    var option = new RadioButton
                    {
                        Left = 10,
                        Top = 6,
                        Width = optionBox.Width - 20,
                        Height = 40,
                        Text = ((char)('A' + i)) + ". " + NormalizeMathTextPlain(options[i]),
                        Tag = "answer:" + i,
                        Font = ReadableExamFont(12, false),
                        ForeColor = Palette.Text,
                        BackColor = Color.White,
                        UseCompatibleTextRendering = true,
                        Enabled = true
                    };
                    object saved;
                    option.Checked = _answers.TryGetValue(qid, out saved) && JsonUtil.Text(saved) == i.ToString();
                    option.CheckedChanged += (s, e) => SaveCurrentAnswer(main);
                    optionBox.Controls.Add(option);
                    answerContainer.Controls.Add(optionBox);
                }
            }

            _questionWebView.DocumentCompleted += (s, e) =>
            {
                try
                {
                    if (_questionWebView.Document?.Body != null)
                    {
                        var loadedHeight = Math.Max(minQuestionAreaHeight, _questionWebView.Document.Body.ScrollRectangle.Height + 24);
                        _questionWebView.Height = loadedHeight;
                        answerContainer.Top = 58 + loadedHeight + 16;
                    }
                }
                catch { }
            };
            _questionWebView.DocumentText = BuildQuestionHtml(passageTitle, passageText, passageImage, questionText, questionImage);

            var prev = SecondaryButton("Previous", 32, 18, 120);
            prev.Enabled = _current > 0;
            prev.Click += (s, e) => { SaveCurrentAnswer(main); _current--; ShowWaecExam(); };
            footer.Controls.Add(prev);
            var next = PrimaryButton(_current == _questions.Count - 1 ? "Review" : "Next", main.Width - 164, 18, 120);
            next.Click += (s, e) => { SaveCurrentAnswer(main); if (_current < _questions.Count - 1) _current++; ShowWaecExam(); };
            footer.Controls.Add(next);
        }

        // ---- JAMB-style simulated interface (Phase 2) ----
        // One shared timer across every subject in the exam's ExamGroup, with live
        // tab-switching between them - the one piece Phase 1 explicitly deferred. _exam/
        // _session/_questions/_answers/_current are repurposed as "whichever subject's tab
        // is active right now"; SwitchJambSubject is what parks the outgoing subject's state
        // in the _jamb*ByExamId dictionaries and restores (or first-time loads) the incoming
        // one. TimerTick, SaveCurrentAnswer, SyncServerTimer, and CurrentRemainingSeconds are
        // all completely unchanged - the shared clock works because LanServerService now
        // anchors every sibling subject's own SessionRecord.EndsAt to the same
        // GroupSessionRecord the moment each subject is first begun, so the active subject's
        // own per-session timer response IS the group's shared countdown.
        private void EnterJambExamMode()
        {
            _jambMode = true;
            try
            {
                var began = _client.BeginExam(Value(_session, "id", "Id"));
                if (began.ContainsKey("session") && began["session"] is Dictionary<string, object> updatedSession)
                    _session = updatedSession;
                SyncServerTimer(began);
            }
            catch { }

            _localExamStartTick = Environment.TickCount;
            _localExamDurationSeconds = Math.Max(60, JsonUtil.Int(Raw(_exam, "duration_seconds", "DurationSeconds"), 3600));

            _jambGroupId = Value(_exam, "group_id", "GroupId");
            var activeExamId = Value(_exam, "id", "Id");
            _jambExamOrder.Clear();
            _jambExamByExamId.Clear();
            _jambSessionByExamId.Clear();
            _jambQuestionsByExamId.Clear();
            _jambAnswersByExamId.Clear();
            _jambCurrentByExamId.Clear();

            _examMode = true;
            _current = 0;
            var sessionId = Value(_session, "id", "Id");
            _answerBackupPath = Path.Combine(_backupDir, sessionId + ".json");
            RestoreAnswersFromBackup();

            _jambExamOrder.Add(activeExamId);
            _jambExamByExamId[activeExamId] = _exam;
            _jambSessionByExamId[activeExamId] = _session;
            _jambQuestionsByExamId[activeExamId] = _questions;
            _jambAnswersByExamId[activeExamId] = _answers;
            _jambCurrentByExamId[activeExamId] = 0;

            RefreshJambGroupRoster();

            _offlineSince = null;
            _pendingAutoSubmit = false;
            _lastSaveSecond = -1;
            TopMost = true;
            FormBorderStyle = FormBorderStyle.None;
            WindowState = FormWindowState.Maximized;
            _timer.Start();
            ShowJambExam();
        }

        // Fetches the group's shared-timer state and every sibling subject's own summary
        // (status/can_start, the same shape ExamChoicePayload already produces) in one
        // round trip - see LanClient.GroupExams/LanServerService.GroupExamsForStudent.
        // Never overwrites a subject already cached with its full question list; it only
        // fills in subjects not yet opened this sitting, and the group_session_id once the
        // admin server has one (it's created server-side the moment any sibling subject is
        // first begun, so it may still be blank for a brief moment right after the very
        // first BeginExam call above).
        private void RefreshJambGroupRoster()
        {
            try
            {
                var groupData = _client.GroupExams(_jambGroupId, _studentId);
                if (!Convert.ToBoolean(groupData.ContainsKey("success") ? groupData["success"] : false)) return;
                var groupSessionId = Value(groupData, "group_session_id", "GroupSessionId");
                if (!string.IsNullOrWhiteSpace(groupSessionId)) _jambGroupSessionId = groupSessionId;
                foreach (var obj in JsonUtil.List(Raw(groupData, "exams", "Exams")))
                {
                    var examDict = obj as Dictionary<string, object>;
                    if (examDict == null) continue;
                    var id = Value(examDict, "id", "Id");
                    if (id.Length == 0) continue;
                    if (!_jambExamOrder.Contains(id)) _jambExamOrder.Add(id);
                    if (!_jambExamByExamId.ContainsKey(id)) _jambExamByExamId[id] = examDict;
                }
            }
            catch { }
        }

        private void ShowJambExam()
        {
            _root.Controls.Clear();
            _questionPanel = null;
            _questionWebView = null;
            var headerWidth = Math.Max(960, ClientSize.Width);
            var header = new Panel { Dock = DockStyle.Top, Height = 92, BackColor = Palette.Navy };
            header.Controls.Add(Label("JAMB UTME \u2014 COMPUTER BASED TEST", 22, 10, 14, true, Math.Max(380, headerWidth - 700), Color.White));
            var simBadge = new Panel { Left = 22, Top = 38, Width = 380, Height = 20, BackColor = Palette.Coral };
            simBadge.Controls.Add(new Label
            {
                Text = "SIMULATION \u2014 NOT AN OFFICIAL JAMB PLATFORM",
                Dock = DockStyle.Fill,
                TextAlign = ContentAlignment.MiddleCenter,
                ForeColor = Color.White,
                Font = new Font("Segoe UI", 8.5f, FontStyle.Bold),
                UseCompatibleTextRendering = true
            });
            header.Controls.Add(simBadge);
            _lanLabel = Label("LAN: Connected", 22, 64, 9, false, Math.Max(380, headerWidth - 700), Palette.SoftText);
            header.Controls.Add(_lanLabel);
            var submitTop = PrimaryButton("Submit Test", headerWidth - 350, 24, 150);
            submitTop.Click += (s, e) => SubmitJambGroup();
            header.Controls.Add(submitTop);
            var calcTop = SecondaryButton("Calculator", headerWidth - 350 - 136, 24, 126);
            calcTop.Click += (s, e) => ShowCalculator();
            header.Controls.Add(calcTop);
            _timeLabel = Label(TimeText(), Math.Max(748, headerWidth - 210), 24, 13, true, 200, Color.White);
            header.Controls.Add(_timeLabel);
            _root.Controls.Add(header);

            var tabStrip = new Panel { Dock = DockStyle.Top, Height = 46, BackColor = Palette.Background };
            var activeExamId = Value(_exam, "id", "Id");
            var tabLeft = 12;
            foreach (var examId in _jambExamOrder)
            {
                var id = examId;
                Dictionary<string, object> examInfo;
                _jambExamByExamId.TryGetValue(id, out examInfo);
                var label = examInfo != null ? Value(examInfo, "subject", "Subject") : "";
                if (string.IsNullOrWhiteSpace(label)) label = examInfo != null ? Value(examInfo, "title", "Title") : "Subject";
                var isActive = id == activeExamId;
                var tabBtn = new Button
                {
                    Text = label,
                    Left = tabLeft,
                    Top = 6,
                    Width = Math.Max(120, label.Length * 9 + 24),
                    Height = 34,
                    FlatStyle = FlatStyle.Flat,
                    BackColor = isActive ? Palette.Blue : Palette.LightButton,
                    ForeColor = isActive ? Color.White : Palette.Text,
                    Font = new Font("Segoe UI", 10, FontStyle.Bold)
                };
                tabBtn.FlatAppearance.BorderColor = isActive ? Palette.Blue : Palette.Border;
                tabBtn.Click += (s, e) => SwitchJambSubject(id);
                tabStrip.Controls.Add(tabBtn);
                tabLeft += tabBtn.Width + 8;
            }
            _root.Controls.Add(tabStrip);

            var content = new Panel { Dock = DockStyle.Fill, BackColor = Palette.Background };
            var availableWidth = Math.Max(960, ClientSize.Width);
            var availableHeight = Math.Max(620, ClientSize.Height - header.Height - tabStrip.Height);
            var sideWidth = 286;
            var gap = 24;
            var mainWidth = Math.Min(820, availableWidth - sideWidth - gap - 96);
            var top = 24;
            var cardHeight = Math.Max(520, availableHeight - top - 40);
            var totalWidth = sideWidth + gap + mainWidth;
            var left = Math.Max(24, (availableWidth - totalWidth) / 2);
            var side = Card(left, top, sideWidth, cardHeight);
            var main = Card(left + sideWidth + gap, top, mainWidth, cardHeight);
            content.Controls.Add(side);
            content.Controls.Add(main);
            _root.Controls.Add(content);

            const int studentBadgeWidth = 242;
            side.Controls.Add(CreateLargeStudentBadge((sideWidth - studentBadgeWidth) / 2, 20));
            var attempted = 0;
            for (var i = 0; i < _questions.Count; i++)
            {
                if (_answers.ContainsKey(QuestionId(_questions[i], i))) attempted++;
            }
            side.Controls.Add(Label("Attempted " + attempted + " of " + _questions.Count, 18, 174, 10, true, 240, Palette.Muted));
            side.Controls.Add(Label("Questions", 18, 196, 11, true, 230, Palette.Text));
            var questionNav = new Panel { Left = 18, Top = 228, Width = 242, Height = Math.Max(230, cardHeight - 332), AutoScroll = true, BorderStyle = BorderStyle.None };
            for (var i = 0; i < _questions.Count; i++)
            {
                var index = i;
                var button = new Button
                {
                    Text = (i + 1).ToString(),
                    Left = (i % 5) * 46,
                    Top = (i / 5) * 40,
                    Width = 40,
                    Height = 34,
                    FlatStyle = FlatStyle.Flat,
                    BackColor = _answers.ContainsKey(QuestionId(_questions[i], i)) ? Palette.GreenSoft : Palette.LightButton,
                    ForeColor = Palette.Text,
                    Font = new Font("Segoe UI", 9, FontStyle.Bold),
                    TextAlign = ContentAlignment.MiddleCenter
                };
                if (i == _current) { button.BackColor = Palette.Blue; button.ForeColor = Color.White; }
                button.Click += (s, e) => { SaveCurrentAnswer(main); _current = index; ShowJambExam(); };
                questionNav.Controls.Add(button);
            }
            side.Controls.Add(questionNav);

            var submit = PrimaryButton("Submit Test", 18, cardHeight - 58, 242);
            submit.Click += (s, e) => SubmitJambGroup();
            side.Controls.Add(submit);

            RenderJambQuestion(main);
        }

        // Deliberately near-identical to RenderQuestion()/RenderWaecQuestion() above (same
        // webview + plain-radio-option layout the real JAMB CBT uses) - the only functional
        // difference is Previous/Next re-rendering via ShowJambExam() so the tab strip and
        // shared timer stay on screen.
        private void RenderJambQuestion(Panel main)
        {
            _questionPanel = main;
            var question = _questions[_current];
            var body = new Panel { Left = 0, Top = 0, Width = main.Width, Height = main.Height - 82, AutoScroll = true, BackColor = Color.White };
            var footer = new Panel { Left = 0, Top = main.Height - 82, Width = main.Width, Height = 80, BackColor = Color.White };
            main.Controls.Add(body);
            main.Controls.Add(footer);

            var innerWidth = main.Width - 64;
            body.Controls.Add(Label("Question " + (_current + 1) + " of " + _questions.Count, 32, 24, 10, true, 260, Palette.Muted));

            var passageGroup = Raw(question, "group", "Group") as Dictionary<string, object>;
            var passageTitle = passageGroup != null ? Value(passageGroup, "title", "Title") : "";
            var passageText = passageGroup != null ? Value(passageGroup, "passage_text", "PassageText") : "";
            var passageImage = LocalizeDataImage(passageGroup != null ? Value(passageGroup, "image", "Image") : "");
            var questionText = Value(question, "text", "Text");
            var questionImage = LocalizeDataImage(Value(question, "image", "Image"));

            const int webViewInitialHeight = 90;
            const int minQuestionAreaHeight = 40;
            _questionWebView = new WebBrowser
            {
                Left = 32,
                Top = 58,
                Width = innerWidth,
                Height = webViewInitialHeight,
                ScrollBarsEnabled = false,
                AllowNavigation = false,
                WebBrowserShortcutsEnabled = false,
                IsWebBrowserContextMenuEnabled = false,
                BackColor = Color.White
            };
            body.Controls.Add(_questionWebView);

            var type = Value(question, "type", "Type").ToLowerInvariant();
            var options = JsonUtil.List(Raw(question, "options", "Options")).Select(JsonUtil.Text).Where(x => x.Length > 0).ToList();
            var isFreeText = type == "essay" || type == "theory" || type == "fill_blank" || type == "fill_in_the_blank" || !options.Any();
            var answerAreaHeight = isFreeText ? 230 : Math.Max(60, options.Count * 56 + 20);

            var answerContainer = new Panel { Left = 0, Top = 58 + webViewInitialHeight + 16, Width = main.Width, Height = answerAreaHeight, BackColor = Color.White };
            body.Controls.Add(answerContainer);

            if (isFreeText)
            {
                var answer = new TextBox
                {
                    Left = 32,
                    Top = 0,
                    Width = innerWidth,
                    Height = 190,
                    Multiline = true,
                    ScrollBars = ScrollBars.Vertical,
                    Tag = "answer",
                    Font = ReadableExamFont(12, false),
                    ForeColor = Palette.Text,
                    BackColor = Color.White
                };
                object saved;
                if (_answers.TryGetValue(QuestionId(question, _current), out saved)) answer.Text = JsonUtil.Text(saved);
                answerContainer.Controls.Add(answer);
            }
            else
            {
                for (var i = 0; i < options.Count; i++)
                {
                    var option = new RadioButton
                    {
                        Left = 38,
                        Top = i * 56,
                        Width = innerWidth - 8,
                        Height = 54,
                        Text = ((char)('A' + i)) + ". " + NormalizeMathTextPlain(options[i]),
                        Tag = "answer:" + i,
                        Font = ReadableExamFont(12, false),
                        ForeColor = Palette.Text,
                        BackColor = Color.White,
                        UseCompatibleTextRendering = true,
                        Enabled = true
                    };
                    object saved;
                    option.Checked = _answers.TryGetValue(QuestionId(question, _current), out saved) && JsonUtil.Text(saved) == i.ToString();
                    option.CheckedChanged += (s, e) => SaveCurrentAnswer(main);
                    answerContainer.Controls.Add(option);
                }
            }

            _questionWebView.DocumentCompleted += (s, e) =>
            {
                try
                {
                    if (_questionWebView.Document?.Body != null)
                    {
                        var loadedHeight = Math.Max(minQuestionAreaHeight, _questionWebView.Document.Body.ScrollRectangle.Height + 24);
                        _questionWebView.Height = loadedHeight;
                        answerContainer.Top = 58 + loadedHeight + 16;
                    }
                }
                catch { }
            };
            _questionWebView.DocumentText = BuildQuestionHtml(passageTitle, passageText, passageImage, questionText, questionImage);

            var prev = SecondaryButton("Previous", 32, 18, 120);
            prev.Enabled = _current > 0;
            prev.Click += (s, e) => { SaveCurrentAnswer(main); _current--; ShowJambExam(); };
            footer.Controls.Add(prev);
            var next = PrimaryButton(_current == _questions.Count - 1 ? "Review" : "Next", main.Width - 164, 18, 120);
            next.Click += (s, e) => { SaveCurrentAnswer(main); if (_current < _questions.Count - 1) _current++; ShowJambExam(); };
            footer.Controls.Add(next);
        }

        // Saves the outgoing subject's live state into its slot, then either restores an
        // already-visited subject's state (no network call) or starts/resumes it for the
        // first time this sitting - same StartSession -> BeginExam -> LoadExamDetail calls
        // the classic single-exam flow makes, just without leaving this screen. BeginExam
        // is what anchors this subject's own SessionRecord.EndsAt to the group's shared
        // deadline (see LanServerService.ResolveSessionEndsAt) the first time any subject,
        // including this one, is begun.
        private void SwitchJambSubject(string examId)
        {
            var outgoingId = Value(_exam, "id", "Id");
            if (examId == outgoingId) { ShowJambExam(); return; }

            SaveCurrentAnswer(_questionPanel);
            _jambExamByExamId[outgoingId] = _exam;
            _jambSessionByExamId[outgoingId] = _session;
            _jambQuestionsByExamId[outgoingId] = _questions;
            _jambAnswersByExamId[outgoingId] = _answers;
            _jambCurrentByExamId[outgoingId] = _current;

            List<Dictionary<string, object>> cachedQuestions;
            if (_jambQuestionsByExamId.TryGetValue(examId, out cachedQuestions))
            {
                _exam = _jambExamByExamId[examId];
                _session = _jambSessionByExamId[examId];
                _questions = cachedQuestions;
                _answers = _jambAnswersByExamId[examId];
                _current = _jambCurrentByExamId.ContainsKey(examId) ? _jambCurrentByExamId[examId] : 0;
                _answerBackupPath = Path.Combine(_backupDir, Value(_session, "id", "Id") + ".json");
                ShowJambExam();
                return;
            }

            try
            {
                Cursor = Cursors.WaitCursor;
                var started = _client.StartSession(_studentId, examId);
                if (!Convert.ToBoolean(started.ContainsKey("success") ? started["success"] : false))
                {
                    Cursor = Cursors.Default;
                    MessageBox.Show(this, JsonUtil.Text(started.ContainsKey("message") ? started["message"] : "Could not open this subject."), "Subject unavailable");
                    RestoreOutgoingJambSubject(outgoingId);
                    return;
                }
                _exam = started["exam"] as Dictionary<string, object>;
                _session = started["session"] as Dictionary<string, object>;
                var began = _client.BeginExam(Value(_session, "id", "Id"));
                if (began.ContainsKey("session") && began["session"] is Dictionary<string, object> updatedSession)
                    _session = updatedSession;
                SyncServerTimer(began);
                _answerBackupPath = Path.Combine(_backupDir, Value(_session, "id", "Id") + ".json");
                LoadExamDetail();
                RestoreAnswersFromBackup();
                Cursor = Cursors.Default;
            }
            catch (Exception ex)
            {
                Cursor = Cursors.Default;
                MessageBox.Show(this, "Could not open this subject: " + ex.Message, "Subject unavailable");
                RestoreOutgoingJambSubject(outgoingId);
                return;
            }

            _current = 0;
            if (!_jambExamOrder.Contains(examId)) _jambExamOrder.Add(examId);
            _jambExamByExamId[examId] = _exam;
            _jambSessionByExamId[examId] = _session;
            _jambQuestionsByExamId[examId] = _questions;
            _jambAnswersByExamId[examId] = _answers;
            _jambCurrentByExamId[examId] = 0;
            ShowJambExam();
        }

        private void RestoreOutgoingJambSubject(string outgoingId)
        {
            _exam = _jambExamByExamId[outgoingId];
            _session = _jambSessionByExamId[outgoingId];
            _questions = _jambQuestionsByExamId[outgoingId];
            _answers = _jambAnswersByExamId[outgoingId];
            _current = _jambCurrentByExamId.ContainsKey(outgoingId) ? _jambCurrentByExamId[outgoingId] : 0;
            ShowJambExam();
        }

        private void SubmitJambGroup()
        {
            if (_submitting) return;
            SaveCurrentAnswer(_questionPanel);
            var activeExamId = Value(_exam, "id", "Id");
            _jambAnswersByExamId[activeExamId] = _answers;
            _jambCurrentByExamId[activeExamId] = _current;

            _dialogOpen = true;
            var confirm = MessageBox.Show(this, "Submit this test now? Every subject you've started will be submitted.", "Submit Test", MessageBoxButtons.YesNo, MessageBoxIcon.Question);
            _dialogOpen = false;
            if (confirm != DialogResult.Yes) return;
            _submitting = true;
            SubmitJambGroupInBackground(
                onSuccess: () => FinishSubmitted("Your test has been submitted.", "Submitted"),
                onFailure: message =>
                {
                    _submitting = false;
                    _dialogOpen = true;
                    MessageBox.Show(this, message, "Submit failed");
                    _dialogOpen = false;
                });
        }

        private void AutoSubmitJambGroup()
        {
            if (_submitting) return;
            _submitting = true;
            SubmitJambGroupInBackground(
                onSuccess: () => FinishSubmitted("Time is up. Your test has been submitted.", "Time up"),
                onFailure: _ =>
                {
                    _submitting = false;
                    MarkLanDisconnected(DateTime.UtcNow);
                    _pendingAutoSubmit = true;
                    UpdateLanLabel("LAN: Time up - submitting when available", Palette.Coral);
                });
        }

        private void SubmitJambGroupInBackground(Action onSuccess, Action<string> onFailure)
        {
            var activeExamId = Value(_exam, "id", "Id");
            var answersSnapshot = new Dictionary<string, object>(_answers);
            // The group_session_id normally arrives via RefreshJambGroupRoster right after
            // the first BeginExam call - in the rare case it's still blank (that call hasn't
            // come back yet), fall back to submitting just the active subject rather than
            // leaving the student stuck with a Submit button that does nothing.
            if (string.IsNullOrWhiteSpace(_jambGroupSessionId))
            {
                RefreshJambGroupRoster();
            }
            if (string.IsNullOrWhiteSpace(_jambGroupSessionId))
            {
                SubmitInBackground(onSuccess, onFailure);
                return;
            }
            var groupSessionId = _jambGroupSessionId;
            new Task(() =>
            {
                try
                {
                    var submitted = _client.SubmitGroupSession(groupSessionId, activeExamId, answersSnapshot);
                    var ok = Convert.ToBoolean(submitted.ContainsKey("success") ? submitted["success"] : false);
                    BeginInvoke((MethodInvoker)(() =>
                    {
                        if (ok) onSuccess();
                        else onFailure(JsonUtil.Text(submitted.ContainsKey("message") ? submitted["message"] : "The LAN server rejected the submission."));
                    }));
                }
                catch (Exception ex)
                {
                    BeginInvoke((MethodInvoker)(() => onFailure(ex.Message)));
                }
            }).Start();
        }

        private static string BuildQuestionHtml(string passageTitle, string passageText, string passageImage, string questionText, string questionImage)
        {
            var sb = new StringBuilder();
            sb.Append("<!DOCTYPE html><html><head><meta charset='utf-8'>");
            // Without this, the WebBrowser control defaults to legacy IE7 emulation
            // regardless of which real IE version is installed - this just asks it to use
            // the best document mode available instead, which is what lets the table/
            // inline-block layout below (matrices, stacked fractions) render correctly.
            sb.Append("<meta http-equiv='X-UA-Compatible' content='IE=edge'>");
            sb.Append("<style>");
            sb.Append("body{font-family:'Segoe UI',Arial,sans-serif;font-size:13px;color:#162233;margin:4px 0;padding:0;line-height:1.6;}");
            sb.Append("p{margin:0 0 8px 0;}ul,ol{margin:0 0 8px 0;padding-left:20px;}");
            sb.Append("table{border-collapse:collapse;width:100%;margin:0 0 8px 0;}td,th{border:1px solid #ccd;padding:4px 8px;}");
            sb.Append(".passage{background:#f0f4fb;border-left:3px solid #1860b4;padding:10px 14px;margin:0 0 14px 0;}");
            sb.Append(".ptitle{font-weight:bold;color:#1860b4;margin:0 0 6px 0;font-size:12px;}");
            sb.Append("img{max-width:100%;height:auto;}");
            // Math notation - a matrix built as its own small table (overriding the generic
            // table rule above via the higher-specificity .matrix class) and a fraction as a
            // numerator block over a denominator block, both inline so they sit within a
            // normal line of question text.
            sb.Append("table.matrix{display:inline-table;border-collapse:collapse;margin:0 4px;vertical-align:middle;width:auto;}");
            sb.Append("table.matrix td{border:none;padding:2px 10px;text-align:center;}");
            sb.Append("table.matrix.matrix-bracketed{border-left:2px solid #162233;border-right:2px solid #162233;}");
            sb.Append(".frac{display:inline-block;text-align:center;vertical-align:middle;margin:0 3px;}");
            sb.Append(".fracnum{display:block;border-bottom:1px solid #162233;padding:0 4px;line-height:1.3;}");
            sb.Append(".fracden{display:block;padding:0 4px;line-height:1.3;}");
            sb.Append("</style></head><body>");
            if (!string.IsNullOrWhiteSpace(passageText) || !string.IsNullOrWhiteSpace(passageImage))
            {
                sb.Append("<div class='passage'>");
                if (!string.IsNullOrWhiteSpace(passageTitle))
                    sb.Append("<p class='ptitle'>").Append(HtmlSafeText(passageTitle)).Append("</p>");
                if (!string.IsNullOrWhiteSpace(passageText))
                    sb.Append(LooksLikeHtml(passageText) ? passageText : "<p>" + NormalizeMathText(passageText) + "</p>");
                AppendImageTag(sb, passageImage);
                sb.Append("</div>");
            }
            if (!string.IsNullOrWhiteSpace(questionText))
                sb.Append(LooksLikeHtml(questionText) ? questionText : "<p>" + NormalizeMathText(questionText) + "</p>");
            AppendImageTag(sb, questionImage);
            sb.Append("</body></html>");
            return sb.ToString();
        }

        private static void AppendImageTag(StringBuilder sb, string imageSrc)
        {
            if (string.IsNullOrWhiteSpace(imageSrc)) return;
            sb.Append("<p><img src=\"").Append(HtmlSafeText(imageSrc).Replace("\"", "&quot;")).Append("\"></p>");
        }

        private static bool LooksLikeHtml(string text)
        {
            if (string.IsNullOrWhiteSpace(text)) return false;
            return text.IndexOf('<') >= 0 && (
                text.IndexOf("</", StringComparison.Ordinal) >= 0 ||
                text.IndexOf("/>", StringComparison.Ordinal) >= 0 ||
                text.IndexOf("<br", StringComparison.OrdinalIgnoreCase) >= 0 ||
                text.IndexOf("<p", StringComparison.OrdinalIgnoreCase) >= 0 ||
                text.IndexOf("<div", StringComparison.OrdinalIgnoreCase) >= 0
            );
        }

        private static string HtmlSafeText(string text)
        {
            return (text ?? "").Replace("&", "&amp;").Replace("<", "&lt;").Replace(">", "&gt;");
        }

        // Ported from backend/frontend/src/components/RichQuizText.jsx's normalizeMathText -
        // the web app's own LaTeX-ish-to-readable converter for exactly this same
        // teacher-authored question text. Kept the same Greek-letter/operator table and
        // overall regex pipeline for consistency (so the same question reads the same way on
        // both platforms), but since this is a real embedded browser engine rather than
        // React's plain-DOM text nodes, matrices and fractions are built as real HTML
        // (<table>, stacked <span>s) instead of the web's flat text fallback ("(a)/(b)",
        // nothing at all for matrices - that construct doesn't exist anywhere else in this
        // codebase yet).
        private static readonly Regex MatrixRegex = new Regex(
            @"\\begin\{(?<kind>matrix|pmatrix|bmatrix|vmatrix)\}(?<body>.*?)\\end\{\k<kind>\}",
            RegexOptions.Singleline | RegexOptions.Compiled);

        private static readonly Regex FractionRegex = new Regex(
            @"\\(?:dfrac|tfrac|frac)\{(?<num>[^{}]+)\}\{(?<den>[^{}]+)\}",
            RegexOptions.Compiled);

        private static readonly Tuple<Regex, string>[] MathSymbolReplacements =
        {
            Tuple.Create(new Regex(@"\\cup\b"), "∪"), Tuple.Create(new Regex(@"\\cap\b"), "∩"),
            Tuple.Create(new Regex(@"\\emptyset\b"), "∅"), Tuple.Create(new Regex(@"\\times\b"), "×"),
            Tuple.Create(new Regex(@"\\div\b"), "÷"), Tuple.Create(new Regex(@"\\cdot\b"), "·"),
            Tuple.Create(new Regex(@"\\pm\b"), "±"), Tuple.Create(new Regex(@"\\approx\b"), "≈"),
            Tuple.Create(new Regex(@"\\propto\b"), "∝"), Tuple.Create(new Regex(@"\\rightarrow\b"), "→"),
            Tuple.Create(new Regex(@"\\to\b"), "→"), Tuple.Create(new Regex(@"\\leq\b"), "≤"),
            Tuple.Create(new Regex(@"\\geq\b"), "≥"), Tuple.Create(new Regex(@"\\neq\b"), "≠"),
            Tuple.Create(new Regex(@"\\infty\b"), "∞"), Tuple.Create(new Regex(@"\\in\b"), "∈"),
            Tuple.Create(new Regex(@"\\notin\b"), "∉"), Tuple.Create(new Regex(@"\\subseteq\b"), "⊆"),
            Tuple.Create(new Regex(@"\\subset\b"), "⊂"), Tuple.Create(new Regex(@"\\supseteq\b"), "⊇"),
            Tuple.Create(new Regex(@"\\supset\b"), "⊃"), Tuple.Create(new Regex(@"\\degree\b"), "°"),
            Tuple.Create(new Regex(@"\\circ\b"), "°"), Tuple.Create(new Regex(@"\\Omega\b"), "Ω"),
            Tuple.Create(new Regex(@"\\omega\b"), "ω"), Tuple.Create(new Regex(@"\\mu\b"), "μ"),
            Tuple.Create(new Regex(@"\\alpha\b"), "α"), Tuple.Create(new Regex(@"\\beta\b"), "β"),
            Tuple.Create(new Regex(@"\\gamma\b"), "γ"), Tuple.Create(new Regex(@"\\delta\b"), "δ"),
            Tuple.Create(new Regex(@"\\Delta\b"), "Δ"), Tuple.Create(new Regex(@"\\theta\b"), "θ"),
            Tuple.Create(new Regex(@"\\lambda\b"), "λ"), Tuple.Create(new Regex(@"\\rho\b"), "ρ"),
            Tuple.Create(new Regex(@"\\pi\b"), "π"), Tuple.Create(new Regex(@"\\sigma\b"), "σ"),
            Tuple.Create(new Regex(@"\\qquad\b"), " "), Tuple.Create(new Regex(@"\\quad\b"), " "),
            Tuple.Create(new Regex(@"\\%"), "%"), Tuple.Create(new Regex(@"\\,"), " "),
            Tuple.Create(new Regex(@"\\;"), " "), Tuple.Create(new Regex(@"\\:"), " "),
        };

        // internal (not private) so a same-assembly test can exercise it directly, same
        // reasoning as CloudSyncService.ApplyProcessedResults in the admin app.
        internal static string NormalizeMathText(string text)
        {
            var value = text ?? "";

            // Same OCR/encoding-mojibake fixups normalizeMathText carries - same source data.
            value = value
                .Replace("â€¢", "-").Replace("â€“", "-").Replace("â€”", "-")
                .Replace("â€˜", "'").Replace("â€™", "'")
                .Replace("â€œ", "\"").Replace("â€\u009d", "\"").Replace("â€¦", "...")
                .Replace("Â°", "°").Replace("Â±", "±").Replace("Ã—", "×").Replace("Ã·", "÷");

            // Math-mode delimiters just mark "this is LaTeX" - no content of their own once
            // this text is already being treated as math.
            value = Regex.Replace(value, @"\${2}([^$]+)\${2}", "$1");
            value = Regex.Replace(value, @"\$([^$\n]+)\$", "$1");
            value = Regex.Replace(value, @"\\\((.*?)\\\)", "$1");
            value = Regex.Replace(value, @"\\\[(.*?)\\\]", "$1", RegexOptions.Singleline);
            value = Regex.Replace(value, @"\\left\b", "");
            value = Regex.Replace(value, @"\\right\b", "");

            // Matrices and fractions are pulled out into placeholders built from control
            // characters only (never a letter or digit alone) so none of the later
            // letter/digit-pattern regexes below (superscripts, chemistry-style subscripts)
            // can ever partially match inside a placeholder and corrupt it before it's
            // restored - and so each one's own cell/operand text gets HTML-escaped
            // individually, while the <table>/<span> markup wrapping it never does.
            var matrixHtml = new List<string>();
            value = MatrixRegex.Replace(value, match =>
            {
                matrixHtml.Add(BuildMatrixTable(match.Groups["body"].Value, match.Groups["kind"].Value));
                return "\u0001" + (matrixHtml.Count - 1) + "\u0001";
            });

            var fractionHtml = new List<string>();
            value = FractionRegex.Replace(value, match =>
            {
                var numerator = HtmlSafeText(match.Groups["num"].Value.Trim());
                var denominator = HtmlSafeText(match.Groups["den"].Value.Trim());
                fractionHtml.Add("<span class='frac'><span class='fracnum'>" + numerator + "</span><span class='fracden'>" + denominator + "</span></span>");
                return "\u0002" + (fractionHtml.Count - 1) + "\u0002";
            });

            value = Regex.Replace(value, @"\\sqrt\{([^{}]+)\}", "√($1)");
            value = Regex.Replace(value, @"\\(?:text|mathrm|mathbf|textbf|operatorname|ce)\{([^{}]+)\}", "$1");
            value = value.Replace("\\{", "{").Replace("\\}", "}");
            value = Regex.Replace(value, @"#(?=\d)", "N");
            value = Regex.Replace(value, @"\\\s+", " ");

            foreach (var replacement in MathSymbolReplacements)
            {
                value = replacement.Item1.Replace(value, replacement.Item2);
            }

            value = Regex.Replace(value, @"\\([#$%&_^{}])", "$1");
            value = Regex.Replace(value, @"\\([A-Za-z]+)", "$1");

            // Everything above operated on raw text; escape what's left for safe HTML
            // embedding before the exponent/subscript patterns below, which only ever match
            // plain punctuation/alphanumerics that HtmlSafeText never touches either way.
            value = HtmlSafeText(value);

            value = Regex.Replace(value, @"\^\{([^{}]+)\}", "<sup>$1</sup>");
            value = Regex.Replace(value, @"_\{([^{}]+)\}", "<sub>$1</sub>");
            value = Regex.Replace(value, @"\^([+-]?\d+(?:\.\d+)?)", "<sup>$1</sup>");
            value = Regex.Replace(value, @"_([A-Za-z0-9]+)", "<sub>$1</sub>");
            value = Regex.Replace(value, @"\b([A-Za-z]+)/?s(-?\d+)\b", "$1s<sup>$2</sup>");
            value = Regex.Replace(value, @"\b((?:c|d)?m)3\b", "$1<sup>3</sup>", RegexOptions.IgnoreCase);
            value = Regex.Replace(value, @"\b(mol|dm|cm|mm)3\b", "$1<sup>3</sup>", RegexOptions.IgnoreCase);
            value = Regex.Replace(value, @"\)(\d+)", ")<sub>$1</sub>");
            value = Regex.Replace(value, @"([A-Z][a-z]?)(\d+)", "$1<sub>$2</sub>");
            value = Regex.Replace(value, @"[{}]", "");
            value = Regex.Replace(value, @"[ \t]{2,}", " ");
            value = value.Replace("\n", "<br>");

            for (var i = 0; i < matrixHtml.Count; i++) value = value.Replace("\u0001" + i + "\u0001", matrixHtml[i]);
            for (var i = 0; i < fractionHtml.Count; i++) value = value.Replace("\u0002" + i + "\u0002", fractionHtml[i]);

            return value;
        }

        // Rows separated by \\, cells by & - the standard LaTeX array syntax. "matrix" has no
        // brackets at all (per LaTeX's own convention); pmatrix/bmatrix/vmatrix all get the
        // same simple vertical-line bracket here rather than trying to distinguish round vs.
        // square vs. bar shapes in plain CSS - "render clearly" doesn't require pixel-perfect
        // LaTeX fidelity, just an unambiguous, readable matrix instead of raw source text.
        private static string BuildMatrixTable(string body, string kind)
        {
            var rows = Regex.Split((body ?? "").Trim(), @"\\\\")
                .Select(row => row.Trim())
                .Where(row => row.Length > 0)
                .ToList();
            if (rows.Count == 0) return "";
            var bracketed = !string.Equals(kind, "matrix", StringComparison.OrdinalIgnoreCase);
            var sb = new StringBuilder();
            sb.Append("<table class=\"matrix").Append(bracketed ? " matrix-bracketed" : "").Append("\"><tbody>");
            foreach (var row in rows)
            {
                sb.Append("<tr>");
                foreach (var cell in row.Split('&'))
                {
                    sb.Append("<td>").Append(HtmlSafeText(cell.Trim())).Append("</td>");
                }
                sb.Append("</tr>");
            }
            sb.Append("</tbody></table>");
            return sb.ToString();
        }

        // Plain-text counterpart of NormalizeMathText, for the answer options list - those
        // render as native RadioButton/Label controls (see the options loop above), not the
        // WebBrowser used for the question stem, so there is no HTML renderer available and
        // a raw "\frac{1}{2}" or "\begin{pmatrix}..." was showing up completely unconverted.
        // Fractions and matrices fall back to flat text (matrices have no precedent anywhere
        // else in this codebase; fractions use the same "(a)/(b)" flat form the web app's own
        // normalizeMathText.jsx already falls back to) since a plain Label can't stack a
        // fraction or draw a bracketed table the way the embedded browser can.
        internal static string NormalizeMathTextPlain(string text)
        {
            var value = text ?? "";

            value = value
                .Replace("â€¢", "-").Replace("â€“", "-").Replace("â€”", "-")
                .Replace("â€˜", "'").Replace("â€™", "'")
                .Replace("â€œ", "\"").Replace("â€\u009d", "\"").Replace("â€¦", "...")
                .Replace("Â°", "°").Replace("Â±", "±").Replace("Ã—", "×").Replace("Ã·", "÷");

            value = Regex.Replace(value, @"\${2}([^$]+)\${2}", "$1");
            value = Regex.Replace(value, @"\$([^$\n]+)\$", "$1");
            value = Regex.Replace(value, @"\\\((.*?)\\\)", "$1");
            value = Regex.Replace(value, @"\\\[(.*?)\\\]", "$1", RegexOptions.Singleline);
            value = Regex.Replace(value, @"\\left\b", "");
            value = Regex.Replace(value, @"\\right\b", "");

            value = MatrixRegex.Replace(value, match => BuildMatrixPlainText(match.Groups["body"].Value, match.Groups["kind"].Value));
            value = FractionRegex.Replace(value, match => "(" + match.Groups["num"].Value.Trim() + ")/(" + match.Groups["den"].Value.Trim() + ")");

            value = Regex.Replace(value, @"\\sqrt\{([^{}]+)\}", "√($1)");
            value = Regex.Replace(value, @"\\(?:text|mathrm|mathbf|textbf|operatorname|ce)\{([^{}]+)\}", "$1");
            value = value.Replace("\\{", "{").Replace("\\}", "}");
            value = Regex.Replace(value, @"#(?=\d)", "N");
            value = Regex.Replace(value, @"\\\s+", " ");

            foreach (var replacement in MathSymbolReplacements)
            {
                value = replacement.Item1.Replace(value, replacement.Item2);
            }

            value = Regex.Replace(value, @"\\([#$%&_^{}])", "$1");
            value = Regex.Replace(value, @"\\([A-Za-z]+)", "$1");

            value = Regex.Replace(value, @"\^\{([+-]?[0-9]+)\}", match => ToSuperscript(match.Groups[1].Value));
            value = Regex.Replace(value, @"\^\{([^{}]+)\}", "^($1)");
            value = Regex.Replace(value, @"_\{([+-]?[0-9]+)\}", match => ToSubscript(match.Groups[1].Value));
            value = Regex.Replace(value, @"_\{([^{}]+)\}", "_($1)");
            value = Regex.Replace(value, @"\^([+-]?\d+(?:\.\d+)?)", match => ToSuperscript(match.Groups[1].Value));
            value = Regex.Replace(value, @"_([A-Za-z0-9]+)", match => ToSubscript(match.Groups[1].Value));

            value = Regex.Replace(value, @"[{}]", "");
            value = Regex.Replace(value, @"[ \t]{2,}", " ");

            return value.Trim();
        }

        private static string BuildMatrixPlainText(string body, string kind)
        {
            var rows = Regex.Split((body ?? "").Trim(), @"\\\\")
                .Select(row => string.Join(" ", row.Split('&').Select(cell => cell.Trim()).Where(cell => cell.Length > 0)))
                .Where(row => row.Length > 0)
                .ToList();
            if (rows.Count == 0) return "";
            var bracketed = !string.Equals(kind, "matrix", StringComparison.OrdinalIgnoreCase);
            var joined = string.Join("; ", rows);
            return bracketed ? "[" + joined + "]" : joined;
        }

        private static readonly Dictionary<char, char> SuperscriptMap = new Dictionary<char, char>
        {
            { '0', '\u2070' }, { '1', '\u00B9' }, { '2', '\u00B2' }, { '3', '\u00B3' }, { '4', '\u2074' },
            { '5', '\u2075' }, { '6', '\u2076' }, { '7', '\u2077' }, { '8', '\u2078' }, { '9', '\u2079' },
            { '+', '\u207A' }, { '-', '\u207B' },
        };

        private static readonly Dictionary<char, char> SubscriptMap = new Dictionary<char, char>
        {
            { '0', '\u2080' }, { '1', '\u2081' }, { '2', '\u2082' }, { '3', '\u2083' }, { '4', '\u2084' },
            { '5', '\u2085' }, { '6', '\u2086' }, { '7', '\u2087' }, { '8', '\u2088' }, { '9', '\u2089' },
            { '+', '\u208A' }, { '-', '\u208B' },
        };

        private static string ToSuperscript(string digits)
        {
            return new string(digits.Select(c => SuperscriptMap.ContainsKey(c) ? SuperscriptMap[c] : c).ToArray());
        }

        private static string ToSubscript(string digits)
        {
            return new string(digits.Select(c => SubscriptMap.ContainsKey(c) ? SubscriptMap[c] : c).ToArray());
        }

        // The Instructions screen shows this in a plain TextBox, not the WebBrowser used for
        // question text - a TextBox has no HTML renderer at all, so tags like <br> from the
        // exam builder's rich-text editor would otherwise show up as literal text.
        private static string HtmlToPlainText(string value)
        {
            var text = value ?? "";
            if (text.IndexOf('<') < 0) return text;
            var looksLikeHtml = Regex.IsMatch(text, @"</[a-z]+>|<br\s*/?>|<p[\s>]|<div[\s>]|<li[\s>]", RegexOptions.IgnoreCase);
            if (!looksLikeHtml) return text;

            var result = Regex.Replace(text, @"<\s*br\s*/?>", "\n", RegexOptions.IgnoreCase);
            result = Regex.Replace(result, @"</\s*(p|div|li|h[1-6]|tr)\s*>", "\n", RegexOptions.IgnoreCase);
            result = Regex.Replace(result, @"<\s*li[^>]*>", "- ", RegexOptions.IgnoreCase);
            result = Regex.Replace(result, @"<[^>]+>", "");
            result = result
                .Replace("&nbsp;", " ")
                .Replace("&lt;", "<")
                .Replace("&gt;", ">")
                .Replace("&quot;", "\"")
                .Replace("&#39;", "'")
                .Replace("&apos;", "'")
                .Replace("&amp;", "&");
            result = Regex.Replace(result, @"[ \t]+\n", "\n");
            result = Regex.Replace(result, @"\n{3,}", "\n\n");
            return result.Trim();
        }

        private void SaveCurrentAnswer(Control container)
        {
            if (!_examMode || _questions.Count == 0 || container == null) return;
            var qid = QuestionId(_questions[_current], _current);
            foreach (Control control in AllControls(container))
            {
                if (control.Tag == null) continue;
                var tag = JsonUtil.Text(control.Tag);
                if (tag == "answer" && control is TextBox)
                {
                    var value = ((TextBox)control).Text;
                    if (string.IsNullOrWhiteSpace(value)) _answers.Remove(qid); else _answers[qid] = value;
                }
                if (tag.StartsWith("answer:") && control is RadioButton && ((RadioButton)control).Checked)
                {
                    _answers[qid] = tag.Substring("answer:".Length);
                }
            }
        }

        private void SubmitExam()
        {
            if (_submitting) return;
            SaveCurrentAnswer(_questionPanel);
            _dialogOpen = true;
            var confirm = MessageBox.Show(this, "Submit your exam now?", "Submit", MessageBoxButtons.YesNo, MessageBoxIcon.Question);
            _dialogOpen = false;
            if (confirm != DialogResult.Yes) return;
            _submitting = true;
            SubmitInBackground(
                onSuccess: () => FinishSubmitted("Exam submitted successfully.", "Submitted"),
                onFailure: message =>
                {
                    _submitting = false;
                    _dialogOpen = true;
                    MessageBox.Show(this, message, "Submit failed");
                    _dialogOpen = false;
                });
        }

        /// <summary>
        /// Runs _client.Submit on a background Task and marshals the outcome back via
        /// BeginInvoke - _client.Submit is a blocking HttpWebRequest call that can take up
        /// to ~45s on a slow/offline LAN (LanClient.PostWithRetry: 3 attempts x 15s timeout
        /// each, plus backoff sleeps between them). All three callers here used to run it
        /// directly on the UI thread (the manual Submit button, "offline 15s -> auto-submit",
        /// and "time's up -> auto-submit" - the latter two inside TimerTick, which fires once
        /// a second while an exam is open and had no guard against re-entering on every
        /// following tick), so one stuck attempt froze the whole window - Windows shows "Not
        /// Responding" and the exam content stops painting - for up to 45+ seconds, and could
        /// stay frozen indefinitely once a connection blip crossed the retry threshold, since
        /// each tick just queued up another blocking attempt right after the last one. Callers
        /// set/clear the shared _submitting guard themselves since each needs it at a
        /// different point (before the confirm dialog vs. before starting a background
        /// attempt). onSuccess/onFailure run on the UI thread, so they can touch controls or
        /// show dialogs directly.
        /// </summary>
        private void SubmitInBackground(Action onSuccess, Action<string> onFailure)
        {
            var sessionId = Value(_session, "id", "Id");
            var answersSnapshot = new Dictionary<string, object>(_answers);
            new Task(() =>
            {
                try
                {
                    var submitted = _client.Submit(sessionId, answersSnapshot);
                    var ok = Convert.ToBoolean(submitted.ContainsKey("success") ? submitted["success"] : false);
                    BeginInvoke((MethodInvoker)(() =>
                    {
                        if (ok) onSuccess();
                        else onFailure(JsonUtil.Text(submitted.ContainsKey("message") ? submitted["message"] : "The LAN server rejected the submission."));
                    }));
                }
                catch (Exception ex)
                {
                    BeginInvoke((MethodInvoker)(() => onFailure(ex.Message)));
                }
            }).Start();
        }

        private void TimerTick(object sender, EventArgs e)
        {
            if (!_examMode || _session == null) return;
            TopMost = true;
            if (FormBorderStyle != FormBorderStyle.None) FormBorderStyle = FormBorderStyle.None;
            if (WindowState != FormWindowState.Maximized) WindowState = FormWindowState.Maximized;
            SaveCurrentAnswer(_questionPanel);
            var now = DateTime.UtcNow;
            if (_lastSaveSecond != now.Second)
            {
                _lastSaveSecond = now.Second;
                SaveAnswersLocally();
                // _client.SaveAnswers is a blocking HttpWebRequest call that can take up
                // to ~15s per attempt and retries twice on failure (LanClient.PostWithRetry)
                // - calling it directly here used to block this timer's UI thread for as
                // long as 45+ seconds on a slow or congested LAN, during which the whole
                // window stops painting and responding to input (Windows shows "Not
                // Responding"), and a long enough hang gets the process killed outright.
                // Running it on a background task keeps every per-second tick instant;
                // _saveInFlight skips a tick instead of letting slow ticks pile up
                // concurrent requests against the same session.
                if (!_saveInFlight)
                {
                    _saveInFlight = true;
                    var sessionId = Value(_session, "id", "Id");
                    var answersSnapshot = new Dictionary<string, object>(_answers);
                    var tickTime = now;
                    // Task.Run itself needs .NET 4.5 and isn't available against this
                    // project's TargetFrameworkVersion (v4.0) - the Task class and its
                    // instance Start() method have been there since TPL's original 4.0
                    // release, so this gets the same background-thread behavior.
                    new Task(() =>
                    {
                        try
                        {
                            var saved = _client.SaveAnswers(sessionId, answersSnapshot);
                            BeginInvoke((MethodInvoker)(() =>
                            {
                                _saveInFlight = false;
                                if (saved.ContainsKey("session")) _session = saved["session"] as Dictionary<string, object> ?? _session;
                                SyncServerTimer(saved);
                                MarkLanConnected();
                            }));
                        }
                        catch
                        {
                            BeginInvoke((MethodInvoker)(() =>
                            {
                                _saveInFlight = false;
                                MarkLanDisconnected(tickTime);
                            }));
                        }
                    }).Start();
                }
            }
            if (_timeLabel != null) _timeLabel.Text = TimeText();
            if (CurrentRemainingSeconds() == 0)
            {
                if (_jambMode) AutoSubmitJambGroup(); else AutoSubmit("Time is up. Your exam has been submitted.", "Time up");
                return;
            }
            // A LAN outage pauses, it never submits: a disconnected student keeps answering
            // (the UI was never locked), their answers keep landing in the local backup every
            // tick (SaveCurrentAnswer/SaveAnswersLocally above, unconditional), and the
            // autosave attempt just above already retries the LAN connection every second on
            // its own, updating the "LAN: Offline Ns"/"Reconnected" label via
            // MarkLanDisconnected/MarkLanConnected regardless of how long the outage runs.
            // There used to be a second block here that force-submitted the exam once offline
            // for 15s - ending a student's attempt over a network blip, not a real finish. It
            // added nothing else once that submit was removed, so it's gone rather than kept
            // around as dead weight.
        }

        private void AutoSubmit(string message, string title)
        {
            if (_submitting) return;
            _submitting = true;
            SubmitInBackground(
                onSuccess: () => FinishSubmitted(message, title),
                onFailure: _ =>
                {
                    _submitting = false;
                    MarkLanDisconnected(DateTime.UtcNow);
                    _pendingAutoSubmit = true;
                    UpdateLanLabel("LAN: Time up - submitting when available", Palette.Coral);
                });
        }

        private void FinishSubmitted(string message, string title)
        {
            _timer.Stop();
            _examMode = false;
            _pendingAutoSubmit = false;
            _offlineSince = null;
            TopMost = false;
            _dialogOpen = true;
            MessageBox.Show(this, message, title);
            _dialogOpen = false;
            ShowStudentIdLogin();
        }

        private void MarkLanConnected()
        {
            if (_offlineSince.HasValue && !_pendingAutoSubmit) UpdateLanLabel("LAN: Reconnected", Palette.GreenSoft);
            else if (!_pendingAutoSubmit) UpdateLanLabel("LAN: Connected", Palette.GreenSoft);
            else UpdateLanLabel("LAN: Reconnected - exam resumed", Palette.GreenSoft);
            _pendingAutoSubmit = false;
            _offlineSince = null;
        }

        private void MarkLanDisconnected(DateTime now)
        {
            if (!_offlineSince.HasValue) _offlineSince = now;
            // Uncapped - a long outage is meant to be visible (and survivable), not hidden
            // behind a display that used to freeze at "15s" once the old auto-submit kicked in.
            var elapsed = (int)(now - _offlineSince.Value).TotalSeconds;
            UpdateLanLabel("LAN: Offline " + elapsed + "s - your answers are saved, reconnecting automatically", Palette.Coral);
        }

        private void UpdateLanLabel(string text, Color color)
        {
            if (_lanLabel == null) return;
            _lanLabel.Text = text;
            _lanLabel.ForeColor = color;
            _lanLabel.Refresh();
        }

        private void MainFormDeactivate(object sender, EventArgs e)
        {
            if (!_examMode || _session == null) return;
            if (_calculatorOpen || _dialogOpen) return;
            ReportFocusLossInBackground();
            BeginInvoke(new Action(() =>
            {
                TopMost = true;
                WindowState = FormWindowState.Maximized;
                Activate();
            }));
        }

        private void MainFormKeyDown(object sender, KeyEventArgs e)
        {
            // Hidden safety valve: reach the PIN-gated Settings screen even after a successful
            // (possibly wrong-network) auto-connect. Never shown as a button - only works on
            // the Student ID screen, and never during an exam, so it can't be used to escape one.
            if (_onStudentLoginScreen && e.Control && e.Shift && e.KeyCode == Keys.S)
            {
                e.Handled = true;
                e.SuppressKeyPress = true;
                _settingsCameFromLogin = true;
                ShowSettingsGate();
                return;
            }
            if (!_examMode) return;
            if (e.Alt || e.KeyCode == Keys.Escape || e.KeyCode == Keys.LWin || e.KeyCode == Keys.RWin)
            {
                e.Handled = true;
                e.SuppressKeyPress = true;
                ReportFocusLossInBackground();
            }
        }

        /// <summary>
        /// Fire-and-forget: _client.FocusLoss already swallows its own errors ("Focus loss is
        /// non-critical"), but the try/catch around the old direct call still let the
        /// underlying blocking HttpWebRequest run to completion (up to ~45s on a slow/offline
        /// LAN, same as SubmitInBackground above) ON THE UI THREAD before the catch could do
        /// anything - catching an exception doesn't make the call non-blocking. Focus loss
        /// fires on ordinary, frequent events (alt-tab, a popup stealing focus, Esc/Alt/Win),
        /// so this was likely the single most common freeze trigger: any brief LAN slowness
        /// during a completely routine focus change froze the whole exam window.
        /// </summary>
        private void ReportFocusLossInBackground()
        {
            if (_session == null) return;
            var sessionId = Value(_session, "id", "Id");
            new Task(() => { try { _client.FocusLoss(sessionId); } catch { } }).Start();
        }

        private void MainFormClosing(object sender, FormClosingEventArgs e)
        {
            if (!_examMode) return;
            e.Cancel = true;
            _dialogOpen = true;
            MessageBox.Show(this, "Exam is still running. Submit the exam before closing this app.", "Exam running", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            _dialogOpen = false;
        }

        private void ShowCalculator()
        {
            _calculatorOpen = true;
            var form = new Form
            {
                Text = "Calculator",
                Width = 360,
                Height = 430,
                StartPosition = FormStartPosition.CenterParent,
                TopMost = true,
                FormBorderStyle = FormBorderStyle.FixedDialog,
                MaximizeBox = false,
                MinimizeBox = false,
                BackColor = Palette.Background,
                Font = new Font("Segoe UI", 10),
                KeyPreview = true
            };
            form.FormClosed += (s, e) =>
            {
                _calculatorOpen = false;
                if (_examMode)
                {
                    TopMost = true;
                    WindowState = FormWindowState.Maximized;
                    Activate();
                }
            };
            var input = new TextBox
            {
                Left = 16,
                Top = 16,
                Width = 310,
                Height = 34,
                Font = new Font("Segoe UI", 13),
                TextAlign = HorizontalAlignment.Right
            };
            var result = Label("", 16, 58, 12, true, 310, Palette.Blue);
            form.Controls.Add(input);
            form.Controls.Add(result);

            string[,] keys =
            {
                { "7", "8", "9", "/" },
                { "4", "5", "6", "*" },
                { "1", "2", "3", "-" },
                { "0", ".", "(", ")" },
                { "C", "Del", "+", "=" }
            };
            for (var row = 0; row < 5; row++)
            {
                for (var col = 0; col < 4; col++)
                {
                    var key = keys[row, col];
                    var displayKey = key == "/" ? "÷" : key == "*" ? "×" : key;
                    var button = key == "=" ? PrimaryButton(displayKey, 16 + col * 78, 96 + row * 54, 70) : SecondaryButton(displayKey, 16 + col * 78, 96 + row * 54, 70);
                    button.Tag = key;
                    button.Height = 44;
                    button.Font = new Font("Segoe UI", 12, FontStyle.Bold);
                    button.Click += (s, e) =>
                    {
                        var value = JsonUtil.Text(((Button)s).Tag);
                        if (value == "C")
                        {
                            input.Text = "";
                            result.Text = "";
                        }
                        else if (value == "Del")
                        {
                            if (input.Text.Length > 0) input.Text = input.Text.Substring(0, input.Text.Length - 1);
                        }
                        else if (value == "=")
                        {
                            try
                            {
                                var answer = Convert.ToString(new System.Data.DataTable().Compute(NormalizeExpression(input.Text), ""));
                                result.Text = "= " + answer;
                                input.Text = answer;
                                input.SelectionStart = input.Text.Length;
                            }
                            catch { result.Text = "Invalid expression"; }
                        }
                        else
                        {
                            input.Text += value;
                            input.SelectionStart = input.Text.Length;
                        }
                    };
                    form.Controls.Add(button);
                }
            }
            form.Shown += (s, e) =>
            {
                form.Activate();
                input.Focus();
            };
            form.ShowDialog(this);
        }

        private string NormalizeExpression(string expression)
        {
            return (expression ?? "")
                .Replace("×", "*")
                .Replace("÷", "/")
                .Replace("−", "-");
        }

        /// <summary>
        /// Seeds the server-anchored countdown from any LAN response that included
        /// time_remaining_seconds (start-session, begin-exam, and every per-second
        /// save-answers poll). Call this every time a response is read, regardless of
        /// which endpoint produced it.
        /// </summary>
        private void SyncServerTimer(Dictionary<string, object> response)
        {
            if (response == null || !response.ContainsKey("time_remaining_seconds")) return;
            _serverRemainingSeconds = JsonUtil.Int(response["time_remaining_seconds"], 0);
            _serverSyncTickCount = Environment.TickCount;
        }

        /// <summary>
        /// Seconds left, ticked forward locally (via the monotonic Environment.TickCount)
        /// since the last time the admin LAN server told us the real remaining time. Falls
        /// back to a purely local countdown from the exam's configured duration (also
        /// anchored to Environment.TickCount, never a wall clock) if this device has never
        /// received a server-timed response yet (e.g. an old admin build) - see the field
        /// comments on _localExamStartTick/_localExamDurationSeconds for why.
        /// </summary>
        private int CurrentRemainingSeconds()
        {
            if (_serverRemainingSeconds.HasValue)
            {
                var elapsedSeconds = unchecked(Environment.TickCount - _serverSyncTickCount) / 1000;
                return Math.Max(0, _serverRemainingSeconds.Value - Math.Max(0, elapsedSeconds));
            }
            if (_localExamDurationSeconds > 0)
            {
                var elapsedSeconds = unchecked(Environment.TickCount - _localExamStartTick) / 1000;
                return Math.Max(0, _localExamDurationSeconds - Math.Max(0, elapsedSeconds));
            }
            return -1;
        }

        private string TimeText()
        {
            if (_session == null) return "";
            var remaining = CurrentRemainingSeconds();
            if (remaining < 0) return "";
            var span = TimeSpan.FromSeconds(remaining);
            return "Time: " + ((int)span.TotalHours).ToString("00") + ":" + span.Minutes.ToString("00") + ":" + span.Seconds.ToString("00");
        }

        private Control CreateStudentBadge(int left, int top, bool dark)
        {
            var panel = new Panel { Left = left, Top = top, Width = 250, Height = 58, BackColor = dark ? Palette.Navy : Color.White };
            panel.Controls.Add(CreateProfileControl(0, 4, 48));
            var name = Label(DisplayStudentName(), 58, 2, 10, true, 188, dark ? Color.White : Palette.Text);
            var id = Label(DisplayStudentId(), 58, 28, 9, false, 188, dark ? Palette.SoftText : Palette.Muted);
            panel.Controls.Add(name);
            panel.Controls.Add(id);
            return panel;
        }

        private Control CreateLargeStudentBadge(int left, int top)
        {
            var panel = new Panel { Left = left, Top = top, Width = 242, Height = 136, BackColor = Color.White };
            panel.Controls.Add(CreateProfileControl(0, 0, 88));
            panel.Controls.Add(Label(DisplayStudentName(), 102, 6, 12, true, 132, Palette.Text));
            panel.Controls.Add(Label(DisplayStudentId(), 102, 54, 10, true, 132, Palette.Blue));
            var className = Value(_student, "class_name", "ClassName", "class_label", "ClassLabel");
            if (!string.IsNullOrWhiteSpace(className))
            {
                panel.Controls.Add(Label(className, 0, 102, 9, false, 232, Palette.Muted));
            }
            return panel;
        }

        private Control CreateProfileControl(int left, int top, int size)
        {
            var photoData = Value(_student, "profile_picture_data", "ProfilePictureData", "photo_data", "PhotoData");
            if (photoData.StartsWith("data:image/", StringComparison.OrdinalIgnoreCase))
            {
                var dataBox = new PictureBox
                {
                    Left = left,
                    Top = top,
                    Width = size,
                    Height = size,
                    BackColor = Palette.LightButton,
                    SizeMode = PictureBoxSizeMode.Zoom
                };
                MakeCircle(dataBox);
                try { dataBox.Image = ImageFromDataUrl(photoData); return dataBox; } catch { }
            }
            var photoUrl = Value(_student, "profile_picture", "ProfilePicture", "profile_picture_url", "PhotoUrl");
            if (photoUrl.StartsWith("http://", StringComparison.OrdinalIgnoreCase) || photoUrl.StartsWith("https://", StringComparison.OrdinalIgnoreCase))
            {
                var box = new PictureBox
                {
                    Left = left,
                    Top = top,
                    Width = size,
                    Height = size,
                    BackColor = Palette.LightButton,
                    SizeMode = PictureBoxSizeMode.Zoom
                };
                MakeCircle(box);
                try { box.LoadAsync(photoUrl); return box; } catch { }
            }
            var badge = new Label
            {
                Text = Initials(DisplayStudentName()),
                Left = left,
                Top = top,
                Width = size,
                Height = size,
                BackColor = Palette.Blue,
                ForeColor = Color.White,
                TextAlign = ContentAlignment.MiddleCenter,
                Font = new Font("Segoe UI", 12, FontStyle.Bold)
            };
            MakeCircle(badge);
            return badge;
        }

        /// <summary>
        /// Full student profile - guardian, medical, and location details that don't
        /// fit on the small badge shown on the login/instructions screens. Reads the
        /// same _student dictionary the badge does, so it needs no extra sync call;
        /// it just shows more of what's already there (see PackageService.cs's
        /// StudentRecord mapping and backend/exams/exam_views.py's
        /// _offline_student_payload for where these fields come from). A row is
        /// skipped entirely when the school hasn't recorded that field.
        /// </summary>
        private void ShowStudentProfileDialog()
        {
            using (var dialog = new Form())
            {
                dialog.Text = "Student Profile";
                dialog.StartPosition = FormStartPosition.CenterParent;
                dialog.FormBorderStyle = FormBorderStyle.FixedDialog;
                dialog.MaximizeBox = false;
                dialog.MinimizeBox = false;
                dialog.ShowInTaskbar = false;
                dialog.ClientSize = new Size(560, 640);
                dialog.BackColor = Palette.Background;

                var header = new Panel { Dock = DockStyle.Top, Height = 84, BackColor = Palette.Navy };
                header.Controls.Add(CreateProfileControl(20, 14, 56));
                header.Controls.Add(Label(DisplayStudentName(), 88, 16, 13, true, 440, Color.White));
                header.Controls.Add(Label(DisplayStudentId(), 88, 44, 10, false, 440, Palette.SoftText));
                dialog.Controls.Add(header);

                var footer = new Panel { Dock = DockStyle.Bottom, Height = 60, BackColor = Color.White };
                var closeBtn = SecondaryButton("Close", dialog.ClientSize.Width - 24 - 120, 12, 120);
                closeBtn.Click += (s, e) => dialog.Close();
                footer.Controls.Add(closeBtn);
                dialog.Controls.Add(footer);

                var content = new Panel { Dock = DockStyle.Fill, AutoScroll = true, BackColor = Palette.Background };
                var y = 20;
                const int labelLeft = 24;
                const int valueLeft = 190;
                const int rowWidth = 320;

                Action<string> section = title =>
                {
                    content.Controls.Add(Label(title.ToUpperInvariant(), labelLeft, y, 9, true, 480, Palette.Blue));
                    y += 26;
                };
                Action<string, string> row = (label, value) =>
                {
                    if (string.IsNullOrWhiteSpace(value)) return;
                    content.Controls.Add(Label(label, labelLeft, y, 9, true, valueLeft - labelLeft - 10, Palette.Muted));
                    content.Controls.Add(Label(value, valueLeft, y, 10, false, rowWidth, Palette.Text));
                    y += 26;
                };

                section("Personal");
                row("Date of Birth", Value(_student, "date_of_birth", "DateOfBirth"));
                row("Gender", Value(_student, "gender", "Gender"));
                row("Phone", Value(_student, "phone", "Phone"));
                row("Email", Value(_student, "email", "Email"));
                y += 8;

                section("Academic");
                row("Admission Number", Value(_student, "admission_number", "AdmissionNumber"));
                row("Admission Date", Value(_student, "admission_date", "AdmissionDate"));
                row("Class", Value(_student, "class_name", "ClassName"));
                y += 8;

                section("Guardian");
                row("Guardian Name", Value(_student, "guardian_name", "GuardianName"));
                row("Guardian Phone", Value(_student, "guardian_phone", "GuardianPhone"));
                row("Guardian Email", Value(_student, "guardian_email", "GuardianEmail"));
                row("Relationship", Value(_student, "guardian_relation", "GuardianRelation"));
                row("2nd Guardian Name", Value(_student, "second_guardian_name", "SecondGuardianName"));
                row("2nd Guardian Phone", Value(_student, "second_guardian_phone", "SecondGuardianPhone"));
                y += 8;

                section("Location");
                row("State of Origin", Value(_student, "state_of_origin", "StateOfOrigin"));
                row("LGA", Value(_student, "local_government", "LocalGovernment"));
                row("Home Address", Value(_student, "home_address", "HomeAddress"));
                y += 8;

                section("Medical");
                row("Blood Group", Value(_student, "blood_group", "BloodGroup"));
                row("Disability", Value(_student, "disability", "Disability"));
                row("Allergies", Value(_student, "allergies", "Allergies"));
                row("Medical Conditions", Value(_student, "medical_conditions", "MedicalConditions"));

                if (content.Controls.Count == 0)
                {
                    content.Controls.Add(Label(
                        "No additional profile details have been recorded for this student yet.",
                        labelLeft, y, 10, false, 480, Palette.Muted));
                }

                dialog.Controls.Add(content);
                dialog.ShowDialog(this);
            }
        }

        private Image ImageFromDataUrl(string dataUrl)
        {
            var comma = (dataUrl ?? "").IndexOf(',');
            if (comma < 0) throw new InvalidOperationException("Invalid image data.");
            var bytes = Convert.FromBase64String(dataUrl.Substring(comma + 1));
            using (var stream = new MemoryStream(bytes))
            {
                return Image.FromStream(stream);
            }
        }

        private void MakeCircle(Control control)
        {
            var path = new GraphicsPath();
            path.AddEllipse(0, 0, control.Width - 1, control.Height - 1);
            control.Region = new Region(path);
        }

        private string DisplayStudentName()
        {
            var name = Value(_student, "full_name", "FullName", "name", "Name", "email", "Email");
            if (!string.IsNullOrWhiteSpace(name)) return name;
            var first = Value(_student, "first_name", "FirstName");
            var last = Value(_student, "last_name", "LastName");
            name = (first + " " + last).Trim();
            return string.IsNullOrWhiteSpace(name) ? DisplayStudentId() : name;
        }

        private string DisplayStudentId()
        {
            var id = Value(_student, "student_id", "StudentId", "admission_number", "AdmissionNumber", "id", "Id");
            return string.IsNullOrWhiteSpace(id) ? _studentId : id;
        }

        private IEnumerable<Control> AllControls(Control parent)
        {
            foreach (Control control in parent.Controls)
            {
                yield return control;
                foreach (var nested in AllControls(control)) yield return nested;
            }
        }

        private static string Value(Dictionary<string, object> item, params string[] keys)
        {
            if (item == null) return "";
            foreach (var key in keys)
            {
                if (item.ContainsKey(key)) return JsonUtil.Text(item[key]);
            }
            return "";
        }

        private static object Raw(Dictionary<string, object> item, params string[] keys)
        {
            if (item == null) return null;
            foreach (var key in keys)
            {
                if (item.ContainsKey(key)) return item[key];
            }
            return null;
        }

        // Display only - the client never uses this to decide whether an exam can be started,
        // only the server's can_start flag does that (see ShowExamSelection).
        private static string FormatLocalDateTime(string isoValue)
        {
            if (string.IsNullOrWhiteSpace(isoValue)) return "soon";
            DateTime parsed;
            if (DateTime.TryParse(isoValue, null, System.Globalization.DateTimeStyles.RoundtripKind, out parsed))
                return parsed.ToLocalTime().ToString("MMM d, yyyy h:mm tt");
            return isoValue;
        }

        private string QuestionId(Dictionary<string, object> q, int index)
        {
            var id = Value(q, "id", "Id");
            return string.IsNullOrWhiteSpace(id) ? "question_" + index : id;
        }
        private static string Initials(string name)
        {
            var parts = (name ?? "").Split(new[] { ' ' }, StringSplitOptions.RemoveEmptyEntries);
            if (parts.Length == 0) return "SD";
            if (parts.Length == 1) return parts[0].Substring(0, Math.Min(2, parts[0].Length)).ToUpperInvariant();
            return (parts[0].Substring(0, 1) + parts[1].Substring(0, 1)).ToUpperInvariant();
        }
        private void SetStatus(string text, Color color) { if (_status != null) { _status.Text = text; _status.ForeColor = color; _status.Refresh(); } }
        private Panel Card(int left, int top, int width, int height) { return new Panel { Left = left, Top = top, Width = width, Height = height, BackColor = Color.White, BorderStyle = BorderStyle.FixedSingle }; }
        private TextBox Field(Control parent, string label, string value, int left, int top, bool password)
        {
            parent.Controls.Add(Label(label, left, top - 30, 9, true, 220, Palette.Text));
            // Password fields give up 58px on the right to a Show/Hide toggle so the
            // student can confirm their PIN before submitting - plain text ("Show"/"Hide"
            // rather than an eye glyph) since Segoe UI Symbol's eye icon doesn't render
            // reliably on Windows 7, which this app is built to support.
            var boxWidth = password ? 226 - 58 : 226;
            var box = new TextBox { Left = left, Top = top, Width = boxWidth, Height = 34, Text = value, UseSystemPasswordChar = password, Font = new Font("Segoe UI", 11) };
            parent.Controls.Add(box);
            if (password) parent.Controls.Add(PasswordRevealToggle(box, left + boxWidth + 4, top));
            return box;
        }

        private Button PasswordRevealToggle(TextBox box, int left, int top)
        {
            var toggle = new Button
            {
                Text = "Show",
                Left = left,
                Top = top,
                Width = 54,
                Height = 34,
                FlatStyle = FlatStyle.Flat,
                BackColor = Palette.LightButton,
                ForeColor = Palette.Text,
                Font = new Font("Segoe UI", 8, FontStyle.Bold),
                Cursor = Cursors.Hand,
                TabStop = false,
            };
            toggle.FlatAppearance.BorderColor = Palette.Border;
            toggle.Click += (s, e) =>
            {
                box.UseSystemPasswordChar = !box.UseSystemPasswordChar;
                toggle.Text = box.UseSystemPasswordChar ? "Show" : "Hide";
            };
            return toggle;
        }
        private void ApplyNumbersOnly(TextBox box)
        {
            box.KeyPress += (sender, args) =>
            {
                if (!char.IsControl(args.KeyChar) && !char.IsDigit(args.KeyChar)) args.Handled = true;
            };
            box.TextChanged += (sender, args) =>
            {
                var clean = "";
                foreach (char c in box.Text)
                {
                    if (char.IsDigit(c)) clean += c;
                }
                if (clean == box.Text) return;
                var selectionStart = box.SelectionStart;
                box.Text = clean;
                box.SelectionStart = selectionStart > box.Text.Length ? box.Text.Length : selectionStart;
            };
        }
        private Label Label(string text, int left, int top, int size, bool bold, int width, Color color) { return new Label { Text = text, Left = left, Top = top, AutoSize = true, MaximumSize = new Size(width, 0), Font = new Font("Segoe UI", size, bold ? FontStyle.Bold : FontStyle.Regular), ForeColor = color, UseCompatibleTextRendering = true }; }
        private Font MathFont(float size) { try { return new Font("Cambria Math", size, FontStyle.Regular); } catch { return new Font("Segoe UI Symbol", size, FontStyle.Regular); } }
        private Font ReadableExamFont(float size, bool bold) { return new Font("Segoe UI", size, bold ? FontStyle.Bold : FontStyle.Regular); }
        private Button PrimaryButton(string text, int left, int top, int width) { var b = new Button { Text = text, Left = left, Top = top, Width = width, Height = 42, BackColor = Palette.Blue, ForeColor = Color.White, FlatStyle = FlatStyle.Flat, Font = new Font("Segoe UI", 10, FontStyle.Bold) }; b.FlatAppearance.BorderColor = Palette.Blue; return b; }
        private Button SecondaryButton(string text, int left, int top, int width) { var b = PrimaryButton(text, left, top, width); b.BackColor = Palette.LightButton; b.ForeColor = Palette.Text; b.FlatAppearance.BorderColor = Palette.Border; return b; }

        // A small circular glyph button (e.g. the Settings gear) rather than a labeled
        // button - it should read as a quiet app affordance, not invite students to press
        // it out of curiosity. The tooltip carries the label instead of on-screen text.
        private Button IconButton(string glyph, int left, int top, int size, string tooltipText)
        {
            var b = new Button
            {
                Text = glyph,
                Left = left,
                Top = top,
                Width = size,
                Height = size,
                BackColor = Palette.LightButton,
                ForeColor = Palette.Muted,
                FlatStyle = FlatStyle.Flat,
                Font = new Font("Segoe UI Symbol", size * 0.42f, FontStyle.Regular),
                Cursor = Cursors.Hand,
                TabStop = false,
                UseCompatibleTextRendering = true
            };
            b.FlatAppearance.BorderColor = Palette.Border;
            MakeCircle(b);
            var tip = new ToolTip();
            tip.SetToolTip(b, tooltipText);
            return b;
        }
    }

    internal static class Palette
    {
        public static readonly Color Background = Color.FromArgb(244, 247, 251);
        public static readonly Color Navy = Color.FromArgb(15, 32, 55);
        public static readonly Color Text = Color.FromArgb(22, 34, 51);
        public static readonly Color Muted = Color.FromArgb(96, 112, 132);
        public static readonly Color SoftText = Color.FromArgb(196, 207, 221);
        public static readonly Color Border = Color.FromArgb(214, 223, 235);
        public static readonly Color LightButton = Color.FromArgb(235, 241, 248);
        public static readonly Color Blue = Color.FromArgb(24, 96, 180);
        public static readonly Color Green = Color.FromArgb(37, 137, 92);
        public static readonly Color GreenSoft = Color.FromArgb(198, 232, 215);
        public static readonly Color Coral = Color.FromArgb(196, 74, 62);
        public static readonly Color CoralSoft = Color.FromArgb(250, 224, 221);
        public static readonly Color Amber = Color.FromArgb(150, 84, 0);
        public static readonly Color AmberSoft = Color.FromArgb(255, 243, 224);
    }
}