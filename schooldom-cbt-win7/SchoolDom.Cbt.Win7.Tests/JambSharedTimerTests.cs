using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using NUnit.Framework;
using SchoolDom.Cbt.Win7;

namespace SchoolDom.Cbt.Win7.Tests
{
    // Exercises LanServerService's business logic directly (no real TCP listener, no
    // GUI) against an isolated, disposable LocalStore - the same approach used to
    // manually verify Phase 2 of the JAMB/WAEC CBT interface feature, now locked in as
    // an automated regression test so it no longer depends on someone re-running that
    // script by hand.
    [TestFixture]
    public class JambSharedTimerTests
    {
        private string _tempFolder;
        private LocalStore _store;
        private LanServerService _lan;

        [SetUp]
        public void SetUp()
        {
            _tempFolder = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "SchoolDomCbtTests_" + Guid.NewGuid().ToString("N"));
            _store = new LocalStore(_tempFolder);
            _lan = new LanServerService(_store);
        }

        [TearDown]
        public void TearDown()
        {
            try { System.IO.Directory.Delete(_tempFolder, true); } catch { }
        }

        private StudentRecord SeedStudent(string studentId = "STU001")
        {
            var student = new StudentRecord { Id = "s1", StudentId = studentId, FullName = "Test Student", ClassName = "SS3" };
            _store.State.Students.Add(student);
            return student;
        }

        private void SeedJambGroup(string groupId, params string[] memberExamIds)
        {
            var group = new ExamGroupRecord
            {
                Id = groupId,
                Title = "JAMB Mock",
                TimingMode = "general",
                DurationMinutes = 5,
                InterfaceStyle = ExamGroupRecord.InterfaceJamb,
                MemberExamIds = memberExamIds.ToList()
            };
            _store.State.ExamGroups.Add(group);
        }

        private ExamRecord SeedExam(string examId, string groupId, int durationSeconds = 300, string interfaceStyle = "jamb")
        {
            var exam = new ExamRecord
            {
                Id = examId,
                Title = "Mock " + examId,
                Subject = examId,
                ClassName = "SS3",
                DurationSeconds = durationSeconds,
                InterfaceStyle = interfaceStyle,
                GroupId = groupId ?? ""
            };
            _store.State.Exams.Add(exam);
            return exam;
        }

        [Test]
        public void StartSession_PublicExamPayload_IncludesGroupId()
        {
            // Regression test for a real bug caught via live testing: PublicExam() once
            // omitted group_id entirely, so the student app's JAMB-dispatch check
            // (interface_style=="jamb" && group_id non-blank) always read group_id as
            // blank and silently fell back to the classic exam screen for every real
            // JAMB exam - the whole shared-timer/tab feature would have no-opped in
            // production despite every other piece working.
            var student = SeedStudent();
            SeedJambGroup("groupJ", "examB1", "examB2");
            var exam = SeedExam("examB1", "groupJ");

            var result = _lan.StartSession(student, exam);

            Assert.That(result["success"], Is.EqualTo(true));
            var examPayload = (Dictionary<string, object>)result["exam"];
            Assert.That(examPayload["group_id"], Is.EqualTo("groupJ"));
            Assert.That(examPayload["interface_style"], Is.EqualTo("jamb"));
        }

        [Test]
        public void BeginExam_JambGroup_SharesOneDeadlineAcrossSiblingSubjects()
        {
            var student = SeedStudent();
            SeedJambGroup("groupJ", "examB1", "examB2");
            var examMaths = SeedExam("examB1", "groupJ", durationSeconds: 300);
            var examEnglish = SeedExam("examB2", "groupJ", durationSeconds: 300);

            var session1 = _lan.StartSession(student, examMaths);
            var sessionId1 = ((SessionRecord)session1["session"]).Id;
            var begin1 = _lan.BeginExam(sessionId1);
            var remaining1 = (int)begin1["time_remaining_seconds"];

            // A short delay before the student switches tabs, like a real JAMB-style
            // session - without the shared-timer anchor, subject 2 would start its own
            // fresh 300s countdown instead of inheriting subject 1's deadline.
            Thread.Sleep(1100);

            var session2 = _lan.StartSession(student, examEnglish);
            var sessionId2 = ((SessionRecord)session2["session"]).Id;
            var begin2 = _lan.BeginExam(sessionId2);
            var remaining2 = (int)begin2["time_remaining_seconds"];

            // Both must count down from the SAME deadline: subject 2 should read a
            // couple of seconds LESS than subject 1 (time elapsed since subject 1
            // began), never the same full 300s a fresh, independent timer would report.
            Assert.That(remaining2, Is.LessThan(remaining1));
            Assert.That(remaining1 - remaining2, Is.LessThanOrEqualTo(3));
            Assert.That(_store.State.GroupSessions.Count, Is.EqualTo(1),
                "exactly one GroupSessionRecord should anchor both sibling subjects");
        }

        [Test]
        public void BeginExam_StandaloneExam_UsesItsOwnDurationUnaffectedByGrouping()
        {
            var student = SeedStudent();
            var exam = SeedExam("examA", groupId: null, durationSeconds: 120, interfaceStyle: "waec");

            var session = _lan.StartSession(student, exam);
            var sessionId = ((SessionRecord)session["session"]).Id;
            var begin = _lan.BeginExam(sessionId);

            Assert.That((int)begin["time_remaining_seconds"], Is.EqualTo(120).Within(2));
            Assert.That(_store.State.GroupSessions.Count, Is.EqualTo(0));
        }

        [Test]
        public void GroupExamsForStudent_ReturnsSharedTimerAndSiblingStatuses()
        {
            var student = SeedStudent();
            SeedJambGroup("groupJ", "examB1", "examB2");
            var examMaths = SeedExam("examB1", "groupJ");
            SeedExam("examB2", "groupJ");

            var startResult = _lan.StartSession(student, examMaths);
            var sessionId = ((SessionRecord)startResult["session"]).Id;
            _lan.BeginExam(sessionId);

            var roster = _lan.GroupExamsForStudent("groupJ", "STU001");

            Assert.That(roster["success"], Is.EqualTo(true));
            Assert.That(roster.ContainsKey("time_remaining_seconds"), Is.True,
                "a group session must exist once any subject has begun");
            var exams = (List<Dictionary<string, object>>)roster["exams"];
            Assert.That(exams.Count, Is.EqualTo(2));
            var mathsRow = exams.First(e => (string)e["id"] == "examB1");
            var englishRow = exams.First(e => (string)e["id"] == "examB2");
            Assert.That(mathsRow["status"], Is.EqualTo("In Progress"));
            Assert.That(englishRow["status"], Is.EqualTo("Not Started"));
        }

        [Test]
        public void SubmitGroupSession_EndsAllSiblingSessionsAtOnce()
        {
            var student = SeedStudent();
            SeedJambGroup("groupJ", "examB1", "examB2");
            var examMaths = SeedExam("examB1", "groupJ");
            var examEnglish = SeedExam("examB2", "groupJ");

            var startMaths = _lan.StartSession(student, examMaths);
            var sessionIdMaths = ((SessionRecord)startMaths["session"]).Id;
            _lan.BeginExam(sessionIdMaths);

            var startEnglish = _lan.StartSession(student, examEnglish);
            var sessionIdEnglish = ((SessionRecord)startEnglish["session"]).Id;
            _lan.BeginExam(sessionIdEnglish);

            var roster = _lan.GroupExamsForStudent("groupJ", "STU001");
            var groupSessionId = (string)roster["group_session_id"];

            var submitResult = _lan.SubmitGroupSession(groupSessionId, "{\"examId\":\"examB2\",\"answers\":{}}");

            Assert.That(submitResult["success"], Is.EqualTo(true));
            var mathsSession = _store.State.Sessions.First(s => s.Id == sessionIdMaths);
            var englishSession = _store.State.Sessions.First(s => s.Id == sessionIdEnglish);
            Assert.That(mathsSession.Status, Is.EqualTo("submitted"));
            Assert.That(englishSession.Status, Is.EqualTo("submitted"));
        }
    }
}
