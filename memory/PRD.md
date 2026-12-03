# MRS Enterprise HRMS — PRD (iteration 2)

## Problem Statement
Personal HRMS + Attendance + Payroll for MRS Enterprise (Malda, WB). Public website with Home/About/Services/Contact + Admin-only login. Manual employee code. Auto payment system. Professional PDFs with real handwritten signature.

## Personas
- Owner / Admin (Sattar Ali, Proprietor): only role. Full access to employees, attendance, payroll, payments, reports.

## Architecture
- Backend: FastAPI + MongoDB (motor), JWT auth (cookie + Bearer), reportlab PDFs, openpyxl Excel, local disk uploads under `/api/uploads/{logo,signature,photos,documents}`.
- Frontend: React 19 + shadcn/ui + Tailwind + sonner + framer-motion-free. Fonts: Playfair Display + Manrope. Palette: navy `#0F1D42`, gold `#C59B27`, cream `#FDFDF9`, ink `#111`.
- Routing: `/` = public Home, `/login` = admin login, `/admin/*` = protected panel (redirects to `/login` otherwise).

## Implemented (Feb 2026 · v2)
- Public Home Page: navy hero with logo + tagline, About Us, Services (4 modules), Contact Us, responsive mobile menu, sticky nav, gold accent, footer.
- Admin Login (JWT, admin@mrsenterprise.com / admin123). Redirects to `/admin`.
- Dashboard KPIs: Total Employees, Today's Attendance, Monthly Payroll (Gross), Advance Balance, Pending Salary + today breakdown + net payable card.
- Employees: full profile with **manual Employee Code** (MRSxxx), photo, Aadhaar, PAN, mobile, email, address, bank, IFSC, UPI, joining date, dept, designation, daily/monthly salary, OT rate, emergency contact. Document uploads (Aadhaar/PAN/Passbook + Photo). Search by code/name/mobile/designation.
- Attendance: Daily & Monthly (24-23 cycle) with 6 statuses (Present/Absent/Half Day/Leave/Weekly Off/Holiday) + overtime hours. Bulk save + calendar cell-click cycling.
- Payroll: per-day compute, cycle picker, PDF/Excel export, and **Auto Pay All** button that clears remaining balance for the entire active workforce via a single confirmation dialog.
- Transactions: Advances / Bonus / Deductions / Payments with per-type tabs and search.
- Professional PDF Reports (Salary Slip, Payroll, Worker Info):
  - Navy header with big logo + `MRS ENTERPRISE` + subtitle (e.g. `WORKER INFORMATION REPORT`) + gold "Payroll Period" + `Generated On`.
  - Landscape A4 for tabular reports, portrait A4 for salary slip.
  - Dark navy table headers with alternating rows, employee `Code` column.
  - Canvas-drawn footer on every page: navy MRS badge + company name + address (left), handwritten signature image + name (`Sattar Ali`) + `Proprietor` (right), bottom full-width gold band.
- Company Settings: name / address / phone / email / signatory / title + logo upload + signature upload (with previews). Robust logo/signature extension resolution — no hardcoded `.jpeg`.
- Backup/Restore JSON with signature_url + logo_url in settings.

## Tested (v2)
- Backend: 43/43 pytest cases pass. New: employee_code required + editable, /settings/signature + /settings/logo upload, /payroll/auto-pay, PDF layout smoke via pymupdf (landscape + keywords + images), backup contains logo+signature URLs.
- Frontend E2E verified: public home responsive + mobile menu, admin login redirect to `/admin`, sidebar `/admin/*` navigation, employee code shown as prefix in list, Auto Pay dialog, Settings uploads.
- Fixed post-testing: LOGO_PATH extension coupling — backend now globs `mrs_logo.*`, frontend uses `<BrandLogo/>` with settings.logo_url + candidate fallback.

## Fixes & Features (Dec 03, 2026 — Batch 2)
- **Monthly Attendance Labour Count (P0)** — Added a gold "Labour Count" header row above the day numbers in Monthly Calendar UI (tally = Present + Half Day per day). Same row rendered in PDF (gold band) and Excel (gold-filled row).
- **Daily Attendance Status Colors (P0)** — Each row background now tints by selected status: Present→green, Absent→red, Half Day→yellow, Leave→blue, Weekly Off→slate, Holiday→purple. Live updates on status change.
- **Hide Inactive Employees (P0)** — Daily, Monthly Calendar, and Transactions Add-form employee dropdown now show only `status == "active"` employees. Monthly PDF/Excel already filters active-only.
- **Payroll PDF Footer Logo (P0)** — Replaced the navy "MRS" square badge in footer with the actual uploaded logo image (same source as header). Logo size/position professional (16mm square).
- **Advance & Bonus Monthly Records + PDF/Excel (P1)** — Transactions page redesigned:
  - Month picker (ChevronLeft/Right + label), filters txs to that calendar month.
  - "Month Total" KPI shown next to filters.
  - Per-tab PDF and Excel downloads: `GET /api/reports/transactions-pdf?type=<t>&month=YYYY-MM` + `/transactions-excel`. Both include Employee, Code, Date, Type, Amount, Notes, Total row, company header + navy/gold footer with signature.
- **Company Settings Redesign (P1)** — Professional 3-section layout with navy/gold section headers (Company Identity, Authorized Signatory, Brand Assets). New fields:
  - **GST Number (GSTIN)** — separate field, auto-uppercased, max 15 chars; appears in all PDFs/reports header & footer as `GSTIN: <num>  ·  <address>`.
  - **Complete Company Address** — switched to multi-line textarea.
  - **Mobile Number**, **Email Address**, **Signatory Name**, **Signatory Designation** — organized into clean 2-column layout.
  - Sticky "Save Settings" button at bottom.
- **One-time GST migration** — if `address` contains "GSTIN: <15-char>" embedded, migration extracts it into the new `gst_number` field and cleans the address. Safe idempotent.
- **No data loss** — All existing employees / attendance / transactions / settings preserved.

## Fixes & Features (Dec 03, 2026)
- **Father's Name Save Bug (P0)** — RESOLVED. Legacy employee docs on user's VPS had field `fathers_name`; the current code uses `father_name`, so after editing-save, the reload fetched the (empty) correct field while legacy data lived under the old key.
  - Added one-time startup migration in `server.py` that copies `fathers_name` → `father_name` and unsets the legacy key for every existing employee doc.
  - Verified end-to-end: edit → save → full-page reload shows persisted name; Employees list shows column populated.
- **Monthly Attendance PDF & Excel Download (P1)** — SHIPPED.
  - New endpoints: `GET /api/reports/attendance-monthly-pdf?cycle=YYYY-MM` + `GET /api/reports/attendance-monthly-excel?cycle=YYYY-MM`.
  - PDF (landscape A4): MRS logo, company name/address from Settings, "Payroll Period: 24th–23rd", employee × day grid with color-coded P/A/H/L/WO/HO cells, summary columns (Present, Absent, Half, Leave, WO, HO, Working Days), gold TOTAL row, Legend, "Prepared By" line, and the standard canvas-drawn navy/gold footer with signature image + Sattar Ali / Proprietor.
  - Excel: identical data in openpyxl workbook with navy header row, color-coded status cells, gold TOTAL row, legend, "Prepared By" + signature section.
  - Frontend: `Download PDF` and `Download Excel` buttons added to Monthly Calendar tab (uses the currently selected 24-23 cycle).

## Fixes (Feb 26, 2026)
- **Attendance Date Shift Bug (P0)** — RESOLVED. Verified end-to-end via UI + API:
  - Daily save for 2026-07-26 → Monthly Calendar cell at column "26" shows "P" (no +1 shift).
  - Daily save for 2026-07-30 → Monthly Calendar cell at column "30" shows "P".
  - Cycle boundary saves (24 & 23) round-trip correctly.
  - Hardened `formatDate()` in `utils.helpers.js` and Dashboard "Today" line to parse `YYYY-MM-DD` as local calendar date (avoids `new Date("YYYY-MM-DD")` UTC parsing that could shift on non-IST browsers).
  - No database changes, no data reset.

## Backlog (P1)
- Rate limiting on `/api/auth/login`.
- Salary slip WhatsApp / Email delivery (Resend).
- Attendance import from Excel.

## Backlog (P2)
- asyncio.gather for payroll aggregation on larger workforces.
- Split server.py into routers.
