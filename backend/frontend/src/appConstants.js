export const SESSION_KEY = "schooldom.session";
export const LEGACY_SESSION_KEY = "educonnect.session";
export const DEV_PORTAL_SESSION_KEY = "schooldom.dev_portal_session";
export const UI_THEME_KEY = "schooldom.ui_theme";
export const PENDING_AUTH_REDIRECT_KEY = "schooldom.pending_auth_redirect";
export const SUPPORT_EMAIL = "support@schooldom.academy";
export const SUPPORT_MAILTO = `mailto:${SUPPORT_EMAIL}`;
export const API_BASE_URL = (() => {
  const raw = import.meta.env.VITE_API_BASE_URL ?? "";
  if (!raw) return ""; // use relative calls like /api/...
  const trimmed = raw.replace(/\/+$/, "");
  const withoutApi = trimmed.endsWith("/api") ? trimmed.slice(0, -4) : trimmed;
  if (withoutApi.startsWith("http://") || withoutApi.startsWith("https://")) {
    return withoutApi;
  }
  return `${window.location.protocol}//${window.location.host}${withoutApi.startsWith("/") ? withoutApi : `/${withoutApi}`}`;
})();
export const ID_CARD_VERIFY_PATH = "/id-cards/verify";
export const PUBLIC_ROUTES = new Set(["/", "/signin", "/login", "/forgot-password", "/reset-password", "/resource", "/pricing", "/faq", "/privacy", "/terms", ID_CARD_VERIFY_PATH]);
export const AUTH_ROUTES = new Set(["/signin", "/login", "/forgot-password", "/reset-password"]);
export const STUDENT_POLL_INTERVAL_MS = 60 * 1000;
export const TEACHER_POLL_INTERVAL_MS = 30 * 1000;
export const DEFAULT_POLL_INTERVAL_MS = 20 * 1000;
export const MESSAGE_POLL_INTERVAL_MS = 10 * 1000;
export const TEACHER_ATTENDANCE_PREFIX = "/attendance/scan/";
export const ADMIN_ROUTES = [
  { path: "/dashboard", label: "Dashboard" },
  { path: "/performance-heatmap", label: "Performance Analytics" },
  {
    path: "/people-group",
    label: "People",
    children: [
      { path: "/students", label: "Students" },
      { path: "/alumni", label: "Alumni" },
      { path: "/parents", label: "Parent Directory" },
      { path: "/teachers", label: "Teachers" },
      { path: "/non-teaching-staff", label: "Non-Teaching Staff" },
    ]
  },
  {
    path: "/academics-group",
    label: "Academics",
    children: [
      { path: "/classes", label: "Classes" },
      { path: "/attendance", label: "Attendance" },
      { path: "/exams", label: "CBT Exams" },
      { path: "/timetables", label: "Timetables" },
      { path: "/results", label: "Results" },
    ]
  },
  {
    path: "/attendance-analytics-group",
    label: "Attendance Analytics",
    children: [
      { path: "/attendance-analytics", label: "Overview" },
      { path: "/attendance-analytics/daily", label: "Daily Analytics" },
      { path: "/attendance-analytics/term", label: "Termly Reports" },
    ]
  },
  {
    path: "/finance-group",
    label: "Finance & HR",
    children: [
      { path: "/finance", label: "Finance" },
      { path: "/expenses", label: "Expenses" },
      { path: "/sms-wallet", label: "SMS Wallet" },
      { path: "/hr/activity", label: "HR Management" },
      { path: "/payroll", label: "Payroll" },
      { path: "/loan-application", label: "Loan Application" },
    ]
  },
  {
    path: "/admin-group",
    label: "Administration",
    children: [
      { path: "/id-cards", label: "ID Cards" },
      { path: "/documents", label: "Transcripts & Testimonials" },
      { path: "/document-customization", label: "Document Customization" },
      { path: "/inventory", label: "Inventory" },
      { path: "/database-import", label: "Database Import" },
      { path: "/messages", label: "Messages" },
      { path: "/settings", label: "Settings" },
      { path: "/license", label: "License" },
    ]
  },
  {
    path: "/legal-group",
    label: "Legal & Compliance",
    children: [
      { path: "/compliance", label: "Director & Admin Compliance" },
      { path: "/service-agreement", label: "Service Agreement" },
    ]
  },
];
export const ACCOUNTANT_ROUTES = [
  { path: "/finance", label: "Finance" },
  { path: "/expenses", label: "Expenses" },
  { path: "/sms-wallet", label: "SMS Wallet" },
  { path: "/students", label: "Students" },
  { path: "/performance-heatmap", label: "Performance Analytics" },
  { path: "/hr-self-service", label: "Payroll & Leave" },
  { path: "/messages", label: "Messages" },
  { path: "/settings", label: "Settings" },
];
export const ADMIN_ROUTE_SET = new Set([
  ...ADMIN_ROUTES.map((item) => item.path),
  ...ADMIN_ROUTES.filter((item) => item.children).flatMap((item) => item.children.map((child) => child.path)),
  ...ACCOUNTANT_ROUTES.map((item) => item.path)
]);
export const ADMIN_ROUTE_REDIRECTS = {
  "/hr": "/hr/activity",
  "/people-group": "/students",
  "/academics-group": "/classes",
  "/attendance-analytics-group": "/attendance-analytics",
  "/finance-group": "/finance",
  "/admin-group": "/id-cards",
  "/legal-group": "/compliance",
};
export const ADMIN_ENDPOINTS = {
  "/dashboard": "/api/app/dashboard/",
  "/performance-heatmap": "/api/app/performance-heatmap/",
  "/attendance-analytics": "/api/attendance-analytics/dashboard/",
  "/attendance-analytics/daily": "/api/attendance-analytics/daily/",
  "/attendance-analytics/term": "/api/attendance-analytics/term/",
  "/finance": "/api/finance/admin/overview/",
  "/expenses": "/api/finance/admin/expenses/",
  "/sms-wallet": "/api/finance/admin/sms-wallet/",
  "/hr-self-service": "/api/hr/self-service/",
  "/hr/activity": "/api/hr/overview/",
  "/payroll": "/api/hr/payroll/",
  "/non-teaching-staff": "/api/hr/overview/",
  "/students": "/api/app/students/",
  "/parents": "/api/app/parents/",
  "/id-cards": "/api/app/id-cards/",
  "/documents": "/api/app/documents/",
  "/teachers": "/api/app/teachers/",
  "/classes": "/api/app/classes/",
  "/subjects": "/api/app/classes/", // subjects included in classes snapshot
  "/exams": "/api/app/exams/",
  "/timetables": "/api/app/timetables/",
  "/results": "/api/app/results/",
  "/database-import": "/api/app/database-imports/",
  "/messages": "/api/app/messages/",
  "/loan-application": "/api/app/loan-applications/",
  "/inventory": "/api/inventory/dashboard/",
  "/alumni": "/api/alumni/overview/",
  "/settings": "/api/app/school/settings/",
  "/license": "/api/app/license/status/",
  "/document-customization": "/api/app/document-theme/",
  "/compliance": "/api/app/school/settings/",
  "/service-agreement": "/api/app/legal/service-agreement/",
};
export const STUDENT_ROUTES = [
  { path: "/dashboard", label: "Dashboard" },
  { path: "/attendance", label: "Attendance" },
  { path: "/id-card", label: "ID Card" },
  { path: "/fees", label: "School Fees" },
  { path: "/exams", label: "Exams" },
  { path: "/quizzes", label: "Quizzes" },
  { path: "/timetable", label: "Timetable" },
  { path: "/academic-planning", label: "Academic Planning" },
  { path: "/messages", label: "Messages" },
  { path: "/results", label: "Results" },
];
export const STUDENT_ROUTE_SET = new Set(STUDENT_ROUTES.map((item) => item.path));
export const PARENT_ROUTES = [
  { path: "/dashboard", label: "Dashboard" },
  { path: "/fees", label: "School Fees" },
  { path: "/payments", label: "Payment History" },
];
export const PARENT_ROUTE_SET = new Set(PARENT_ROUTES.map((item) => item.path));
export const NON_TEACHING_STAFF_ROLES = [
  "Administrative Assistant",
  "Secretary",
  "Registrar",
  "Accountant",
  "Bursar",
  "Receptionist",
  "Librarian",
  "ICT/IT Support",
  "School Nurse",
  "Security Guard",
  "Driver",
  "Cook/Caterer",
  "Cleaner",
  "Gardener",
  "Maintenance Officer",
  "Store Keeper",
];
export const RECOMMENDED_SUBJECT_GROUPS = [
  {
    stream: "Science",
    subjects: [
      ["English Language", "ENG"],
      ["General Mathematics", "MATH"],
      ["Physics", "PHY"],
      ["Chemistry", "CHEM"],
      ["Biology", "BIO"],
      ["Further Mathematics", "FMATH"],
      ["Agricultural Science", "AGRIC"],
      ["Computer Studies", "COMP"],
      ["Geography", "GEO"],
      ["Civic Education", "CIV"],
    ],
  },
  {
    stream: "Art",
    subjects: [
      ["English Language", "ENG"],
      ["General Mathematics", "MATH"],
      ["Literature in English", "LIT"],
      ["Government", "GOV"],
      ["Christian Religious Studies", "CRS"],
      ["Islamic Religious Studies", "IRS"],
      ["History", "HIST"],
      ["Civic Education", "CIV"],
      ["Fine Arts", "ART"],
      ["Music", "MUS"],
    ],
  },
  {
    stream: "Commercial",
    subjects: [
      ["English Language", "ENG"],
      ["General Mathematics", "MATH"],
      ["Economics", "ECO"],
      ["Commerce", "COM"],
      ["Financial Accounting", "ACC"],
      ["Business Studies", "BUS"],
      ["Office Practice", "OFF"],
      ["Computer Studies", "COMP"],
      ["Government", "GOV"],
      ["Civic Education", "CIV"],
    ],
  },
];
