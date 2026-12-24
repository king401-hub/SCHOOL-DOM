using System.Reflection;
using System.Runtime.CompilerServices;
using System.Runtime.InteropServices;

// Lets SchoolDom.Cbt.Win7.Tests call internal members directly (LocalStore's
// test-only folder constructor, LanServerService's internal-for-testing
// StartSession/BeginExam/GroupExamsForStudent/SubmitGroupSession overloads)
// instead of needing reflection.
[assembly: InternalsVisibleTo("SchoolDom.Cbt.Win7.Tests")]

[assembly: AssemblyTitle("SchoolDom Admin Sync Win7")]
[assembly: AssemblyDescription("Windows 7-compatible SchoolDom admin sync client")]
[assembly: AssemblyConfiguration("")]
[assembly: AssemblyCompany("SchoolDom")]
[assembly: AssemblyProduct("SchoolDom Admin Sync Win7")]
[assembly: AssemblyCopyright("Copyright SchoolDom")]
[assembly: AssemblyTrademark("")]
[assembly: AssemblyCulture("")]
[assembly: ComVisible(false)]
[assembly: Guid("DA53B903-56D3-4D24-AF09-C60E2378037B")]
[assembly: AssemblyVersion("0.3.8.0")]
[assembly: AssemblyFileVersion("0.3.8.0")]
