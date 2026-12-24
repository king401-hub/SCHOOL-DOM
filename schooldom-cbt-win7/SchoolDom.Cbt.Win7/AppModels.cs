using System;
using System.Collections.Generic;
using System.Configuration;

namespace SchoolDom.Cbt.Win7
{
    public class AppState
    {
        public string DeviceId { get; set; }
        public string ActivePackageId { get; set; }
        public string PackageLockedAt { get; set; }
        public string PackageGeneratedAt { get; set; }
        public string CloudUrl { get; set; }
        public string AccessToken { get; set; }
        // "Remember me": issued alongside AccessToken at login (7-day lifetime, see
        // SIMPLE_JWT.REFRESH_TOKEN_LIFETIME), used to silently mint a fresh AccessToken
        // once the short-lived one expires instead of forcing the admin back to
        // ShowCloudLogin() every 1-2 hours. See CloudSyncService.TryRefreshAccessToken().
        public string RefreshToken { get; set; }
        public string LastSyncAt { get; set; }
        public string SchoolName { get; set; }
        public string SchoolCode { get; set; }
        public List<StudentRecord> Students { get; set; }
        public List<ExamRecord> Exams { get; set; }
        public List<SessionRecord> Sessions { get; set; }
        // Synced from the cloud's offline-sync package's top-level "exam_groups" list -
        // the explicit, authoritative record of which exams belong to the same ExamGroup,
        // and that group's own timing_mode/duration_minutes/interface_style. Lets a
        // "jamb"-style group share one timer across every member exam's own SessionRecord
        // (see GroupSessionRecord below and LanServerService.StartSession).
        public List<ExamGroupRecord> ExamGroups { get; set; }
        // One per (GroupId, StudentId) the first time that student starts ANY subject in a
        // "jamb"-style group - every sibling subject's own SessionRecord.EndsAt is then
        // anchored to this same record's EndsAt instead of computing a fresh one from its
        // own exam's DurationSeconds, which is what makes the timer shared across subjects.
        public List<GroupSessionRecord> GroupSessions { get; set; }
        // True when submitted results have not yet been uploaded to the cloud
        public bool HasPendingUpload { get; set; }
        public string LastUploadAttemptAt { get; set; }
        // Shared token for UDP LAN discovery — student app must include this to get a response
        public string DiscoveryToken { get; set; }

        // SHA-256 hash (same unsalted algorithm as the Student CBT app's own
        // LocalSettingsStore.HashPin) of a single Settings PIN the admin configures once
        // here. Broadcast in LanServerService's /health response so every Student CBT
        // terminal on the LAN silently adopts it instead of each one needing its own
        // separately-set PIN - see MainForm.AdoptServerSettingsPin() on that side. Empty
        // until the admin sets one; a terminal talking to a server with no PIN configured
        // keeps using whatever (if anything) it already has set locally.
        public string StudentSettingsPinHash { get; set; }

        // CBT license state, as last reported by the cloud (offline-sync pull or the
        // license-activate endpoint) - never computed locally. LicenseLastVerifiedTickCount
        // is Environment.TickCount captured at the moment that report arrived, which is what
        // LanServerService.HasValidLicenseGrace() anchors its 7-day offline grace window to -
        // a monotonic counter unaffected by the system clock, unlike LicenseLastVerifiedAtUtc
        // (kept only for display).
        public string LicenseStatus { get; set; }
        public string LicenseExpiresAt { get; set; }
        public bool LicenseIsActive { get; set; }
        public string LicenseLastVerifiedAtUtc { get; set; }
        public int LicenseLastVerifiedTickCount { get; set; }

        // "ethernet" (default) or "wifi" - which adapter type the CBT server binds to.
        // Ethernet is preferred automatically; Wi-Fi is only ever used once the admin
        // explicitly switches to it from the dashboard (e.g. a room with no wired LAN
        // run to it), and that choice is remembered across restarts.
        public string PreferredNetworkInterface { get; set; }

        // Set right before the auto-updater launches a silent installer, cleared once a
        // launch shows the app is actually running a newer build. If a later launch finds
        // BOTH still equal to that same (still-outdated) currentVersion/latestVersion pair,
        // the previous silent install evidently didn't take effect (a common failure mode:
        // /VERYSILENT swallows the error if antivirus/Windows hadn't released the file lock
        // on the running exe yet) - see Program.cs.
        public string LastUpdateAttemptFromVersion { get; set; }
        public string LastUpdateAttemptToVersion { get; set; }

        public AppState()
        {
            DeviceId = "device_" + Guid.NewGuid().ToString("N");
            CloudUrl = ConfigurationManager.AppSettings["CloudUrl"] ?? "https://schooldom.academy";
            Students = new List<StudentRecord>();
            Exams = new List<ExamRecord>();
            Sessions = new List<SessionRecord>();
            ExamGroups = new List<ExamGroupRecord>();
            GroupSessions = new List<GroupSessionRecord>();
        }
    }

    public class ExamGroupRecord
    {
        public const string InterfaceClassic = "classic";
        public const string InterfaceJamb = "jamb";
        public const string InterfaceWaec = "waec";

        public string Id { get; set; }
        public string Title { get; set; }
        public string TimingMode { get; set; }
        public int? DurationMinutes { get; set; }
        public string InterfaceStyle { get; set; }
        public List<string> MemberExamIds { get; set; }

        public ExamGroupRecord()
        {
            MemberExamIds = new List<string>();
            InterfaceStyle = "classic";
        }
    }

    public class GroupSessionRecord
    {
        public string Id { get; set; }
        public string GroupId { get; set; }
        public string StudentId { get; set; }
        public string StartedAt { get; set; }
        public string EndsAt { get; set; }
        public string Status { get; set; }
        public string SyncStatus { get; set; }
    }

    public class StudentRecord
    {
        public string Id { get; set; }
        public string StudentId { get; set; }
        public string FullName { get; set; }
        public string ClassName { get; set; }
        public string ProfilePicture { get; set; }
        public string ProfilePictureData { get; set; }
        public bool IsActive { get; set; } = true;

        // Full profile fields, synced from the cloud's offline-sync package
        // (backend/exams/exam_views.py _offline_student_payload) - shown on the
        // student terminal's profile view. All optional/blank when the cloud
        // hasn't recorded them, same as everywhere else this data is displayed.
        public string AdmissionNumber { get; set; }
        public string Email { get; set; }
        public string Phone { get; set; }
        public string DateOfBirth { get; set; }
        public string Gender { get; set; }
        public string AdmissionDate { get; set; }
        public string StateOfOrigin { get; set; }
        public string LocalGovernment { get; set; }
        public string GuardianName { get; set; }
        public string GuardianPhone { get; set; }
        public string GuardianEmail { get; set; }
        public string GuardianRelation { get; set; }
        public string SecondGuardianName { get; set; }
        public string SecondGuardianPhone { get; set; }
        public string BloodGroup { get; set; }
        public string Disability { get; set; }
        public string HomeAddress { get; set; }
        public string Allergies { get; set; }
        public string MedicalConditions { get; set; }
    }

    public class ExamRecord
    {
        public string Id { get; set; }
        public string Title { get; set; }
        public string Subject { get; set; }
        public string ClassName { get; set; }
        public int DurationSeconds { get; set; }
        public string StartsAt { get; set; }
        public string EndsAt { get; set; }
        public string Instructions { get; set; }
        public string PinHash { get; set; }
        public List<QuestionRecord> Questions { get; set; }
        // Synced from the cloud's exam.shuffle_questions - LanServerService.StartSession
        // reads this once, at session creation, to compute that session's own
        // QuestionOrder (see SessionRecord.QuestionOrder below).
        public bool ShuffleQuestions { get; set; }
        // Synced from the cloud's exam.interface_style - "classic" (default), "jamb",
        // or "waec". Read by the student app to pick which screen renders this exam.
        public string InterfaceStyle { get; set; }
        // Synced from the cloud's exam.group_id - which ExamGroupRecord (if any) this
        // exam is a subject of. Empty for a standalone exam.
        public string GroupId { get; set; }

        public ExamRecord()
        {
            Questions = new List<QuestionRecord>();
            InterfaceStyle = "classic";
            GroupId = "";
        }
    }

    public class QuestionRecord
    {
        public string Id { get; set; }
        public string Text { get; set; }
        public string Type { get; set; }
        public double Points { get; set; }
        public string CorrectAnswer { get; set; }
        public string Image { get; set; }
        public List<string> Options { get; set; }
        public QuestionGroupRecord Group { get; set; }

        public QuestionRecord()
        {
            Options = new List<string>();
        }
    }

    public class QuestionGroupRecord
    {
        // The cloud's real group id - lets BuildQuestionOrder keep a comprehension
        // passage's questions together as one shuffle-able unit instead of scattering
        // them, the same way Django's own _question_units groups by question.group_id
        // for the online/web CBT's per-attempt shuffle.
        public string Id { get; set; }
        public string Title { get; set; }
        public string PassageText { get; set; }
        public string Image { get; set; }
    }

    public class SessionRecord
    {
        public string Id { get; set; }
        public string ExamId { get; set; }
        public string StudentId { get; set; }
        public string StudentName { get; set; }
        public string Status { get; set; }
        public string StartedAt { get; set; }
        public string ExamBeganAt { get; set; }
        public string EndsAt { get; set; }
        public string SubmittedAt { get; set; }
        public string SyncStatus { get; set; }
        // How many times a cloud upload attempt for this session has come back without
        // the server confirming it as synced (network failure, or the server's own
        // per-item response marking it unsuccessful) - reset to 0 the moment it is
        // confirmed synced. Used only for admin-facing diagnostics (ShowResultList); the
        // retry loop itself doesn't back off on this, it just tries again next tick.
        public int SyncAttempts { get; set; }
        // The most recent reason this session failed to sync, straight from the cloud's
        // per-item response (e.g. "Student was not found.") or the network exception
        // message - shown in ShowResultList so an admin stuck with a permanently-pending
        // result (e.g. the exam was deleted on the cloud) can see why instead of just
        // watching attempts climb forever.
        public string LastSyncError { get; set; }
        public int FocusLossCount { get; set; }
        public Dictionary<string, object> Answers { get; set; }
        public List<ActivityLogRecord> AuditLogs { get; set; }
        // Admin-awarded marks for written/essay questions, keyed by question Id (these cannot be auto-graded)
        public Dictionary<string, double> ManualScores { get; set; }
        // This session's own question display order - computed once, when the session is
        // first created (LanServerService.StartSession), from LanServerService.
        // BuildQuestionOrder, and never recomputed after that (same idempotency reasoning
        // as ExamBeganAt/EndsAt: a resume must see the exact same order it already started
        // with, not a fresh shuffle). Empty for a session created before this feature
        // existed, or when the exam isn't set to shuffle - GET /api/sessions/{id}/exam
        // falls back to the exam's own stored question order in that case.
        public List<string> QuestionOrder { get; set; }

        public SessionRecord()
        {
            Status = "in_progress";
            SyncStatus = "pending";
            SyncAttempts = 0;
            LastSyncError = "";
            QuestionOrder = new List<string>();
            Answers = new Dictionary<string, object>();
            AuditLogs = new List<ActivityLogRecord>();
            ManualScores = new Dictionary<string, double>();
        }
    }

    public class ActivityLogRecord
    {
        public string Type { get; set; }
        public string Message { get; set; }
        public string CreatedAt { get; set; }
    }
}
