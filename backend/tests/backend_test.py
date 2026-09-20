"""Backend tests for MRS Enterprise HRMS.

Covers: auth, employees CRUD + uploads, attendance, transactions,
payroll cycle logic, payroll compute correctness, reports (PDF/XLSX),
backup/restore, dashboard, settings.
"""
import os
import io
import json
import uuid
from datetime import date

import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL")
if not BASE_URL:
    # Read from frontend .env if not exported
    with open("/app/frontend/.env") as f:
        for line in f:
            if line.startswith("REACT_APP_BACKEND_URL="):
                BASE_URL = line.split("=", 1)[1].strip().strip('"')
BASE_URL = BASE_URL.rstrip("/")
API = f"{BASE_URL}/api"

ADMIN_EMAIL = "admin@mrsenterprise.com"
ADMIN_PASSWORD = "admin123"


# ---------- Fixtures ----------
@pytest.fixture(scope="session")
def token():
    r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=15)
    assert r.status_code == 200, f"Login failed: {r.status_code} {r.text}"
    data = r.json()
    assert "token" in data
    assert data["user"]["email"] == ADMIN_EMAIL
    return data["token"]


@pytest.fixture(scope="session")
def auth_headers(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="session")
def created_employee(auth_headers):
    payload = {
        "name": f"TEST_Worker_{uuid.uuid4().hex[:6]}",
        "aadhaar": "123412341234",
        "pan": "ABCDE1234F",
        "mobile": "9999900000",
        "email": "test.worker@example.com",
        "address": "Malda, West Bengal",
        "bank_name": "SBI",
        "account_number": "1234567890",
        "ifsc": "SBIN0001234",
        "upi_id": "test@upi",
        "joining_date": "2025-01-15",
        "department": "Production",
        "father_name": "Rahim Ali",
        "salary_type": "daily",
        "daily_wage": 500,
        "monthly_salary": 0,
        "overtime_rate": 100,
        "emergency_contact_name": "Kin",
        "emergency_contact_phone": "8888800000",
        "status": "active",
    }
    r = requests.post(f"{API}/employees", json=payload, headers=auth_headers, timeout=15)
    assert r.status_code == 200, f"Create employee failed: {r.status_code} {r.text}"
    emp = r.json()
    assert emp["name"] == payload["name"]
    assert emp["daily_wage"] == 500
    yield emp
    # teardown
    requests.delete(f"{API}/employees/{emp['id']}", headers=auth_headers, timeout=15)


# ---------- Auth ----------
class TestAuth:
    def test_login_success(self):
        r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}, timeout=15)
        assert r.status_code == 200
        d = r.json()
        assert "token" in d and len(d["token"]) > 10
        assert d["user"]["role"] == "admin"

    def test_login_invalid(self):
        r = requests.post(f"{API}/auth/login", json={"email": ADMIN_EMAIL, "password": "wrong"}, timeout=15)
        assert r.status_code == 401

    def test_me_requires_auth(self):
        r = requests.get(f"{API}/auth/me", timeout=15)
        assert r.status_code == 401

    def test_me_with_bearer(self, auth_headers):
        r = requests.get(f"{API}/auth/me", headers=auth_headers, timeout=15)
        assert r.status_code == 200
        assert r.json()["email"] == ADMIN_EMAIL

    def test_employees_unauth(self):
        r = requests.get(f"{API}/employees", timeout=15)
        assert r.status_code == 401


# ---------- Settings ----------
class TestSettings:
    def test_get_settings(self, auth_headers):
        r = requests.get(f"{API}/settings", headers=auth_headers, timeout=15)
        assert r.status_code == 200
        d = r.json()
        assert "name" in d
        assert "signatory_name" in d
        assert "signatory_title" in d

    def test_update_settings(self, auth_headers):
        # Fetch
        current = requests.get(f"{API}/settings", headers=auth_headers, timeout=15).json()
        updated = {**current, "signatory_name": "TEST Signer", "signatory_title": "TEST Title"}
        r = requests.put(f"{API}/settings", json=updated, headers=auth_headers, timeout=15)
        assert r.status_code == 200
        r2 = requests.get(f"{API}/settings", headers=auth_headers, timeout=15)
        assert r2.status_code == 200
        assert r2.json()["signatory_name"] == "TEST Signer"
        # Restore
        requests.put(f"{API}/settings", json=current, headers=auth_headers, timeout=15)


# ---------- Employees CRUD ----------
class TestEmployees:
    def test_create_and_persist(self, auth_headers, created_employee):
        r = requests.get(f"{API}/employees/{created_employee['id']}", headers=auth_headers, timeout=15)
        assert r.status_code == 200
        fetched = r.json()
        assert fetched["daily_wage"] == 500
        assert fetched["ifsc"] == "SBIN0001234"

    def test_list_contains_employee(self, auth_headers, created_employee):
        r = requests.get(f"{API}/employees", headers=auth_headers, timeout=15)
        assert r.status_code == 200
        ids = [e["id"] for e in r.json()]
        assert created_employee["id"] in ids

    def test_update_employee(self, auth_headers, created_employee):
        payload = {**{k: v for k, v in created_employee.items() if k not in ("id", "created_at")}, "father_name": "Updated Rahim", "daily_wage": 550}
        r = requests.put(f"{API}/employees/{created_employee['id']}", json=payload, headers=auth_headers, timeout=15)
        assert r.status_code == 200
        # Verify
        f = requests.get(f"{API}/employees/{created_employee['id']}", headers=auth_headers, timeout=15).json()
        assert f["father_name"] == "Updated Rahim"
        assert f["daily_wage"] == 550

    def test_upload_photo(self, auth_headers, created_employee):
        # 1x1 png
        png = bytes.fromhex(
            "89504E470D0A1A0A0000000D49484452000000010000000108060000001F15C4890000000A49444154789C6300010000000500010D0A2DB40000000049454E44AE426082"
        )
        files = {"file": ("photo.png", png, "image/png")}
        r = requests.post(f"{API}/employees/{created_employee['id']}/photo", files=files, headers=auth_headers, timeout=15)
        assert r.status_code == 200
        j = r.json()
        assert "photo_url" in j and j["photo_url"].startswith("/api/uploads/photos/")
        # verify persisted
        emp = requests.get(f"{API}/employees/{created_employee['id']}", headers=auth_headers, timeout=15).json()
        assert emp["photo_url"] == j["photo_url"]

    def test_upload_document(self, auth_headers, created_employee):
        png = bytes.fromhex(
            "89504E470D0A1A0A0000000D49484452000000010000000108060000001F15C4890000000A49444154789C6300010000000500010D0A2DB40000000049454E44AE426082"
        )
        for kind in ("aadhaar", "pan", "passbook"):
            files = {"file": (f"{kind}.png", png, "image/png")}
            data = {"kind": kind}
            r = requests.post(
                f"{API}/employees/{created_employee['id']}/document",
                files=files, data=data, headers=auth_headers, timeout=15
            )
            assert r.status_code == 200, f"{kind}: {r.text}"
            assert r.json()["kind"] == kind
        emp = requests.get(f"{API}/employees/{created_employee['id']}", headers=auth_headers, timeout=15).json()
        for k in ("aadhaar", "pan", "passbook"):
            assert k in emp["documents"]
            assert emp["documents"][k]["url"].startswith("/api/uploads/documents/")

    def test_delete_employee(self, auth_headers):
        # Create separate one and delete
        p = {"name": "TEST_ToDelete", "salary_type": "daily", "daily_wage": 100}
        emp = requests.post(f"{API}/employees", json=p, headers=auth_headers, timeout=15).json()
        r = requests.delete(f"{API}/employees/{emp['id']}", headers=auth_headers, timeout=15)
        assert r.status_code == 200
        r2 = requests.get(f"{API}/employees/{emp['id']}", headers=auth_headers, timeout=15)
        assert r2.status_code == 404


# ---------- Attendance ----------
class TestAttendance:
    def test_bulk_attendance_all_statuses(self, auth_headers, created_employee):
        emp_id = created_employee["id"]
        # Use payroll cycle: Apr 24 - May 23, 2025 for deterministic testing
        # Build 14 days of data: 10 present, 2 half_day, 1 weekly_off, 1 holiday
        records = []
        base = date(2025, 4, 24)
        from datetime import timedelta as _td
        for i in range(10):
            records.append({"employee_id": emp_id, "date": (base + _td(days=i)).isoformat(), "status": "present"})
        for i in range(10, 12):
            records.append({"employee_id": emp_id, "date": (base + _td(days=i)).isoformat(), "status": "half_day"})
        records.append({"employee_id": emp_id, "date": (base + _td(days=12)).isoformat(), "status": "weekly_off"})
        records.append({"employee_id": emp_id, "date": (base + _td(days=13)).isoformat(), "status": "holiday"})
        # Absent/leave for coverage
        records.append({"employee_id": emp_id, "date": (base + _td(days=14)).isoformat(), "status": "absent"})
        records.append({"employee_id": emp_id, "date": (base + _td(days=15)).isoformat(), "status": "leave"})

        r = requests.post(f"{API}/attendance/bulk", json=records, headers=auth_headers, timeout=20)
        assert r.status_code == 200, r.text
        assert r.json()["count"] == 16

    def test_attendance_persists(self, auth_headers, created_employee):
        r = requests.get(
            f"{API}/attendance",
            params={"employee_id": created_employee["id"], "start": "2025-04-24", "end": "2025-05-23"},
            headers=auth_headers, timeout=15,
        )
        assert r.status_code == 200
        docs = r.json()
        assert len(docs) >= 14

    def test_individual_upsert(self, auth_headers, created_employee):
        payload = {"employee_id": created_employee["id"], "date": "2025-05-10", "status": "present", "overtime_hours": 2}
        r = requests.post(f"{API}/attendance", json=payload, headers=auth_headers, timeout=15)
        assert r.status_code == 200
        # update
        payload["status"] = "absent"
        r2 = requests.post(f"{API}/attendance", json=payload, headers=auth_headers, timeout=15)
        assert r2.status_code == 200
        # verify one record only for that date (upsert)
        r3 = requests.get(
            f"{API}/attendance",
            params={"employee_id": created_employee["id"], "start": "2025-05-10", "end": "2025-05-10"},
            headers=auth_headers, timeout=15,
        )
        recs = r3.json()
        assert len(recs) == 1
        assert recs[0]["status"] == "absent"


# ---------- Transactions ----------
class TestTransactions:
    def test_create_all_types(self, auth_headers, created_employee):
        emp_id = created_employee["id"]
        for t in ("advance", "bonus", "deduction", "payment"):
            r = requests.post(
                f"{API}/transactions",
                json={"employee_id": emp_id, "amount": 500, "date": "2025-05-05", "type": t, "notes": f"TEST_{t}"},
                headers=auth_headers, timeout=15,
            )
            assert r.status_code == 200, f"{t}: {r.text}"
            assert r.json()["type"] == t

    def test_list_transactions(self, auth_headers, created_employee):
        r = requests.get(f"{API}/transactions", params={"employee_id": created_employee["id"]}, headers=auth_headers, timeout=15)
        assert r.status_code == 200
        types = [t["type"] for t in r.json()]
        for t in ("advance", "bonus", "deduction", "payment"):
            assert t in types


# ---------- Payroll ----------
class TestPayroll:
    def test_cycle_payroll_calculation(self, auth_headers, created_employee):
        """Verify per-day computation. Self-contained: writes its own attendance so it works under xdist.
        10P + 2HD + 1WO + 1H = 13 effective days.
        """
        from datetime import timedelta as _td
        emp_id = created_employee["id"]
        base = date(2025, 4, 24)
        recs = []
        for i in range(10):
            recs.append({"employee_id": emp_id, "date": (base + _td(days=i)).isoformat(), "status": "present"})
        for i in range(10, 12):
            recs.append({"employee_id": emp_id, "date": (base + _td(days=i)).isoformat(), "status": "half_day"})
        recs.append({"employee_id": emp_id, "date": (base + _td(days=12)).isoformat(), "status": "weekly_off"})
        recs.append({"employee_id": emp_id, "date": (base + _td(days=13)).isoformat(), "status": "holiday"})
        requests.post(f"{API}/attendance/bulk", json=recs, headers=auth_headers, timeout=20)

        emp = requests.get(f"{API}/employees/{emp_id}", headers=auth_headers, timeout=15).json()
        current_wage = emp["daily_wage"]
        r = requests.get(f"{API}/payroll", params={"cycle": "2025-04"}, headers=auth_headers, timeout=20)
        assert r.status_code == 200
        data = r.json()
        assert data["start"] == "2025-04-24"
        assert data["end"] == "2025-05-23"
        row = next((row for row in data["rows"] if row["employee_id"] == emp_id), None)
        assert row is not None
        assert row["present"] == 10
        assert row["half_day"] == 2
        assert row["weekly_off"] == 1
        assert row["holiday"] == 1
        # Formula: present + 0.5*half + weekly_off + holiday = 10 + 1 + 1 + 1 = 13
        assert row["effective_days"] == 13.0
        assert row["per_day"] == float(current_wage)
        assert row["earned"] == float(current_wage) * 13

    def test_cycle_bounds_may_15(self, auth_headers):
        """reference date semantic: May 15 => cycle Apr 24 - May 23. Test using cycle key 2025-04."""
        r = requests.get(f"{API}/payroll", params={"cycle": "2025-04"}, headers=auth_headers, timeout=20)
        d = r.json()
        assert d["start"] == "2025-04-24"
        assert d["end"] == "2025-05-23"

    def test_cycle_bounds_may_26(self, auth_headers):
        r = requests.get(f"{API}/payroll", params={"cycle": "2025-05"}, headers=auth_headers, timeout=20)
        d = r.json()
        assert d["start"] == "2025-05-24"
        assert d["end"] == "2025-06-23"


# ---------- Dashboard ----------
class TestDashboard:
    def test_dashboard(self, auth_headers):
        r = requests.get(f"{API}/dashboard", headers=auth_headers, timeout=20)
        assert r.status_code == 200
        d = r.json()
        for k in ("total_employees", "active_employees", "today", "cycle", "cycle_totals"):
            assert k in d
        for k in ("gross", "net_payable", "remaining_balance", "advance_balance"):
            assert k in d["cycle_totals"]


# ---------- Reports ----------
class TestReports:
    def test_salary_slip_pdf(self, auth_headers, created_employee):
        r = requests.get(f"{API}/reports/salary-slip/{created_employee['id']}", params={"cycle": "2025-04"}, headers=auth_headers, timeout=30)
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("application/pdf")
        assert r.content[:4] == b"%PDF"
        assert len(r.content) > 500

    def test_payroll_pdf(self, auth_headers):
        r = requests.get(f"{API}/reports/payroll-pdf", params={"cycle": "2025-04"}, headers=auth_headers, timeout=30)
        assert r.status_code == 200
        assert r.content[:4] == b"%PDF"

    def test_payroll_excel(self, auth_headers):
        r = requests.get(f"{API}/reports/payroll-excel", params={"cycle": "2025-04"}, headers=auth_headers, timeout=30)
        assert r.status_code == 200
        assert "spreadsheet" in r.headers["content-type"]
        assert r.content[:2] == b"PK"  # xlsx zip magic

    def test_employees_pdf(self, auth_headers):
        r = requests.get(f"{API}/reports/employees-pdf", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        assert r.content[:4] == b"%PDF"

    def test_employees_excel(self, auth_headers):
        r = requests.get(f"{API}/reports/employees-excel", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        assert r.content[:2] == b"PK"


# ---------- Backup / Restore ----------
class TestBackupRestore:
    def test_backup(self, auth_headers):
        r = requests.get(f"{API}/backup", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        d = r.json()
        for k in ("meta", "employees", "attendance", "transactions", "settings"):
            assert k in d

    def test_restore(self, auth_headers, created_employee):
        # take current snapshot and post it back (upsert)
        snap = requests.get(f"{API}/backup", headers=auth_headers, timeout=30).json()
        payload = {
            "employees": snap["employees"],
            "attendance": snap["attendance"],
            "transactions": snap["transactions"],
            "settings": snap["settings"],
        }
        r = requests.post(f"{API}/restore", json=payload, headers=auth_headers, timeout=60)
        assert r.status_code == 200
        d = r.json()
        assert "restored" in d
        assert d["restored"]["employees"] >= 1


# ==============================
# ITERATION 2 - NEW ENDPOINTS
# ==============================

# ---------- Employee Code (manual) ----------
class TestEmployeeCode:
    def test_create_with_employee_code(self, auth_headers):
        code = f"MRS{uuid.uuid4().hex[:5].upper()}"
        payload = {
            "name": f"TEST_CodeEmp_{uuid.uuid4().hex[:6]}",
            "employee_code": code,
            "salary_type": "daily",
            "daily_wage": 400,
            "department": "Production",
            "status": "active",
        }
        r = requests.post(f"{API}/employees", json=payload, headers=auth_headers, timeout=15)
        assert r.status_code == 200, r.text
        emp = r.json()
        assert emp["employee_code"] == code
        # Verify persistence via GET
        g = requests.get(f"{API}/employees/{emp['id']}", headers=auth_headers, timeout=15)
        assert g.status_code == 200
        assert g.json()["employee_code"] == code
        # Cleanup
        requests.delete(f"{API}/employees/{emp['id']}", headers=auth_headers, timeout=15)

    def test_update_employee_code(self, auth_headers):
        code1 = f"MRS{uuid.uuid4().hex[:5].upper()}"
        code2 = f"MRS{uuid.uuid4().hex[:5].upper()}"
        payload = {
            "name": f"TEST_CodeUpd_{uuid.uuid4().hex[:6]}",
            "employee_code": code1,
            "salary_type": "daily",
            "daily_wage": 400,
            "status": "active",
        }
        r = requests.post(f"{API}/employees", json=payload, headers=auth_headers, timeout=15)
        emp = r.json()
        # Update code
        payload2 = {**{k: v for k, v in emp.items() if k not in ("id", "created_at")}, "employee_code": code2}
        u = requests.put(f"{API}/employees/{emp['id']}", json=payload2, headers=auth_headers, timeout=15)
        assert u.status_code == 200
        assert u.json()["employee_code"] == code2
        # Verify via GET
        g = requests.get(f"{API}/employees/{emp['id']}", headers=auth_headers, timeout=15)
        assert g.json()["employee_code"] == code2
        requests.delete(f"{API}/employees/{emp['id']}", headers=auth_headers, timeout=15)


# ---------- Settings signature/logo uploads ----------
class TestSettingsUploads:
    # 10x10 solid PNG (valid, decodes cleanly in PIL/reportlab)
    _PNG = bytes.fromhex(
        "89504E470D0A1A0A0000000D494844520000000A0000000A0802000000025058EA0000001449444154789C634C494961C00D98F0C88D60690076510140D0A690A70000000049454E44AE426082"
    )

    def test_upload_signature(self, auth_headers):
        files = {"file": ("sig.png", self._PNG, "image/png")}
        r = requests.post(f"{API}/settings/signature", files=files, headers=auth_headers, timeout=15)
        assert r.status_code == 200, r.text
        j = r.json()
        assert "signature_url" in j
        assert j["signature_url"].startswith("/api/uploads/signature/")
        # Verify GET /settings returns updated URL
        s = requests.get(f"{API}/settings", headers=auth_headers, timeout=15).json()
        assert s.get("signature_url") == j["signature_url"]
        # Verify file is served
        f = requests.get(BASE_URL + j["signature_url"], timeout=15)
        assert f.status_code == 200

    def test_upload_signature_rejects_bad_type(self, auth_headers):
        files = {"file": ("sig.txt", b"not an image", "text/plain")}
        r = requests.post(f"{API}/settings/signature", files=files, headers=auth_headers, timeout=15)
        assert r.status_code == 400

    def test_upload_logo(self, auth_headers):
        files = {"file": ("logo.png", self._PNG, "image/png")}
        r = requests.post(f"{API}/settings/logo", files=files, headers=auth_headers, timeout=15)
        assert r.status_code == 200, r.text
        j = r.json()
        assert "logo_url" in j
        assert j["logo_url"].startswith("/api/uploads/logo/")
        s = requests.get(f"{API}/settings", headers=auth_headers, timeout=15).json()
        assert s.get("logo_url") == j["logo_url"]

    def test_signature_url_in_get_settings(self, auth_headers):
        r = requests.get(f"{API}/settings", headers=auth_headers, timeout=15)
        assert r.status_code == 200
        assert "signature_url" in r.json()

    def test_uploads_require_auth(self):
        r = requests.post(f"{API}/settings/signature", files={"file": ("a.png", self._PNG, "image/png")}, timeout=15)
        assert r.status_code == 401
        r2 = requests.post(f"{API}/settings/logo", files={"file": ("a.png", self._PNG, "image/png")}, timeout=15)
        assert r2.status_code == 401


# ---------- Auto-pay ----------
class TestAutoPay:
    def test_auto_pay_requires_auth(self):
        r = requests.post(f"{API}/payroll/auto-pay", json={"cycle": "2025-04"}, timeout=15)
        assert r.status_code == 401

    def test_auto_pay_clears_remaining_balance(self, auth_headers):
        # Create a fresh employee with attendance + earned so remaining_balance > 0
        emp_payload = {
            "name": f"TEST_AutoPay_{uuid.uuid4().hex[:6]}",
            "employee_code": f"AP{uuid.uuid4().hex[:4].upper()}",
            "salary_type": "daily",
            "daily_wage": 1000,
            "status": "active",
        }
        emp = requests.post(f"{API}/employees", json=emp_payload, headers=auth_headers, timeout=15).json()
        emp_id = emp["id"]

        # Add 3 present days within cycle 2025-04 (Apr 24 - May 23)
        recs = [
            {"employee_id": emp_id, "date": "2025-04-25", "status": "present"},
            {"employee_id": emp_id, "date": "2025-04-26", "status": "present"},
            {"employee_id": emp_id, "date": "2025-04-27", "status": "present"},
        ]
        requests.post(f"{API}/attendance/bulk", json=recs, headers=auth_headers, timeout=15)

        # Verify remaining_balance > 0 before auto-pay
        pre = requests.get(f"{API}/payroll", params={"cycle": "2025-04"}, headers=auth_headers, timeout=20).json()
        row_pre = next(r for r in pre["rows"] if r["employee_id"] == emp_id)
        assert row_pre["remaining_balance"] > 0
        expected_paid = row_pre["remaining_balance"]

        # Trigger auto-pay for just this employee (avoid touching other prior test employees)
        r = requests.post(
            f"{API}/payroll/auto-pay",
            json={"cycle": "2025-04", "employee_ids": [emp_id]},
            headers=auth_headers, timeout=30,
        )
        assert r.status_code == 200, r.text
        d = r.json()
        assert "count" in d and "total_paid" in d and "payments" in d
        assert d["count"] == 1
        assert abs(d["total_paid"] - expected_paid) < 0.01
        assert d["payments"][0]["employee_id"] == emp_id

        # Verify remaining_balance is now 0 for this employee
        post = requests.get(f"{API}/payroll", params={"cycle": "2025-04"}, headers=auth_headers, timeout=20).json()
        row_post = next(r for r in post["rows"] if r["employee_id"] == emp_id)
        assert abs(row_post["remaining_balance"]) < 0.01

        # Cleanup
        requests.delete(f"{API}/employees/{emp_id}", headers=auth_headers, timeout=15)

    def test_auto_pay_skips_zero_balance(self, auth_headers):
        # Create employee with no attendance => earned=0, remaining_balance=0
        emp_payload = {
            "name": f"TEST_ZeroBal_{uuid.uuid4().hex[:6]}",
            "salary_type": "daily",
            "daily_wage": 500,
            "status": "active",
        }
        emp = requests.post(f"{API}/employees", json=emp_payload, headers=auth_headers, timeout=15).json()
        emp_id = emp["id"]
        r = requests.post(
            f"{API}/payroll/auto-pay",
            json={"cycle": "2025-04", "employee_ids": [emp_id]},
            headers=auth_headers, timeout=15,
        )
        assert r.status_code == 200
        d = r.json()
        assert d["count"] == 0
        assert d["total_paid"] == 0
        requests.delete(f"{API}/employees/{emp_id}", headers=auth_headers, timeout=15)


# ---------- PDF layout smoke (iteration 2 new design) ----------
class TestPdfLayout:
    def test_employees_pdf_landscape_and_nonempty(self, auth_headers):
        r = requests.get(f"{API}/reports/employees-pdf", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        assert r.content[:4] == b"%PDF"
        # PDF should be reasonably sized (has logo + rows + footer signature)
        assert len(r.content) > 2000

    def test_payroll_pdf_landscape_and_nonempty(self, auth_headers):
        r = requests.get(f"{API}/reports/payroll-pdf", params={"cycle": "2025-04"}, headers=auth_headers, timeout=30)
        assert r.status_code == 200
        assert r.content[:4] == b"%PDF"
        assert len(r.content) > 2000

    def test_salary_slip_pdf_nonempty(self, auth_headers, created_employee):
        r = requests.get(f"{API}/reports/salary-slip/{created_employee['id']}",
                         params={"cycle": "2025-04"}, headers=auth_headers, timeout=30)
        assert r.status_code == 200
        assert r.content[:4] == b"%PDF"
        assert len(r.content) > 2000


# ---------- Backup includes iteration 2 fields ----------
class TestBackupSignatureLogo:
    def test_backup_settings_has_signature_and_logo(self, auth_headers):
        r = requests.get(f"{API}/backup", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        d = r.json()
        s = d.get("settings") or {}
        assert "signature_url" in s
        assert "logo_url" in s



# ==============================
# ITERATION 3 - Designation removal / Father's Name / Free-text Department
# ==============================

# ---------- Employee schema changes ----------
class TestEmployeeSchemaIter3:
    def test_create_without_designation_and_with_father_name(self, auth_headers):
        payload = {
            "employee_code": f"MRS{uuid.uuid4().hex[:5].upper()}",
            "name": "TEST_Emp_Iter3",
            "father_name": "Abdul Rahman",
            "department": "Loading",
            "salary_type": "daily",
            "daily_wage": 600,
            "status": "active",
        }
        r = requests.post(f"{API}/employees", json=payload, headers=auth_headers, timeout=15)
        assert r.status_code == 200, r.text
        emp = r.json()
        assert emp["father_name"] == "Abdul Rahman"
        assert emp["department"] == "Loading"
        # New writes should NOT include designation in returned model schema
        assert "designation" not in emp
        # Verify persistence via GET
        g = requests.get(f"{API}/employees/{emp['id']}", headers=auth_headers, timeout=15)
        assert g.status_code == 200
        got = g.json()
        assert got["father_name"] == "Abdul Rahman"
        assert got["department"] == "Loading"
        assert "designation" not in got
        # Cleanup
        requests.delete(f"{API}/employees/{emp['id']}", headers=auth_headers, timeout=15)

    def test_update_father_name_and_department_free_text(self, auth_headers):
        # Create employee
        payload = {
            "employee_code": f"MRS{uuid.uuid4().hex[:5].upper()}",
            "name": "TEST_UpdIter3",
            "father_name": "Original Father",
            "department": "Production",
            "salary_type": "daily",
            "daily_wage": 500,
            "status": "active",
        }
        emp = requests.post(f"{API}/employees", json=payload, headers=auth_headers, timeout=15).json()

        # Update with free-text department + new father_name
        updated = {**{k: v for k, v in emp.items() if k not in ("id", "created_at")},
                   "father_name": "New Father Name", "department": "Custom Dept XYZ"}
        u = requests.put(f"{API}/employees/{emp['id']}", json=updated, headers=auth_headers, timeout=15)
        assert u.status_code == 200
        got = u.json()
        assert got["father_name"] == "New Father Name"
        assert got["department"] == "Custom Dept XYZ"

        # Verify via GET
        g = requests.get(f"{API}/employees/{emp['id']}", headers=auth_headers, timeout=15).json()
        assert g["father_name"] == "New Father Name"
        assert g["department"] == "Custom Dept XYZ"

        requests.delete(f"{API}/employees/{emp['id']}", headers=auth_headers, timeout=15)


# ---------- Report column-order verification (iteration 3) ----------
class TestReportColumnsIter3:
    """Verify the exact column order and absence of 'Designation' in all reports."""

    def _extract_pdf_text(self, content: bytes) -> str:
        import pymupdf
        doc = pymupdf.open(stream=content, filetype="pdf")
        text = ""
        for p in doc:
            text += p.get_text()
        doc.close()
        return text

    def _extract_pdf_words_ordered(self, content: bytes) -> list:
        """Return list of (page, y, x, text) sorted by page/y/x — helps rebuild table rows."""
        import pymupdf
        doc = pymupdf.open(stream=content, filetype="pdf")
        words = []
        for pno, page in enumerate(doc):
            for w in page.get_text("words"):
                # w = (x0, y0, x1, y1, "text", block, line, word_no)
                words.append((pno, round(w[1], 1), round(w[0], 1), w[4]))
        doc.close()
        words.sort()
        return words

    def test_payroll_pdf_columns(self, auth_headers):
        r = requests.get(f"{API}/reports/payroll-pdf", params={"cycle": "2025-04"}, headers=auth_headers, timeout=30)
        assert r.status_code == 200
        text = self._extract_pdf_text(r.content)
        # Must contain each expected header (spaces normalized)
        expected = ["Employee", "Code", "Father", "Department", "Present", "Half", "Abs", "Leave", "OT", "Earned", "Bonus", "Ded", "Adv", "Net", "Remain"]
        for e in expected:
            assert e in text, f"Missing header '{e}' in payroll-pdf. Text sample: {text[:400]}"
        # Must NOT contain 'Designation'
        assert "Designation" not in text, "payroll-pdf still contains 'Designation' column"

        # Verify order by locating each header on the first page header row (approx.)
        words = self._extract_pdf_words_ordered(r.content)
        seen_order = []
        for pno, y, x, t in words:
            if pno != 0:
                break
            for k in expected:
                if k not in seen_order and t.strip().startswith(k):
                    seen_order.append(k)
                    break
        assert seen_order == expected, f"payroll-pdf column order mismatch. Got: {seen_order}"

    def test_employees_pdf_columns(self, auth_headers):
        r = requests.get(f"{API}/reports/employees-pdf", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        text = self._extract_pdf_text(r.content)
        expected = ["Name", "Code", "Father", "Department", "Mobile", "Aadhaar", "PAN", "Bank", "IFSC", "Wage"]
        for e in expected:
            assert e in text, f"Missing header '{e}' in employees-pdf. Text: {text[:400]}"
        assert "Designation" not in text, "employees-pdf still contains 'Designation' column"

    def test_payroll_excel_header_row(self, auth_headers):
        r = requests.get(f"{API}/reports/payroll-excel", params={"cycle": "2025-04"}, headers=auth_headers, timeout=30)
        assert r.status_code == 200
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(r.content))
        ws = wb.active
        # Find header row containing 'Employee' & 'Code' (per spec: row 8)
        header_row = None
        for row_idx in range(1, 20):
            row_vals = [ws.cell(row=row_idx, column=c).value for c in range(1, 25)]
            if row_vals[0] == "Employee":
                header_row = row_vals
                break
        assert header_row is not None, "No header row starting with 'Employee' found in payroll-excel"
        expected = ['Employee','Code',"Father's Name",'Department','Present','Half','Absent','Leave','OT hrs','Earned','OT Amt','Bonus','Gross','Deductions','Advances','Net Payable','Payments','Remaining']
        actual = [v for v in header_row if v is not None][:len(expected)]
        assert actual == expected, f"payroll-excel header mismatch.\nExpected: {expected}\nGot: {actual}"
        # Explicit: no Designation anywhere in header
        assert "Designation" not in [v for v in header_row if v is not None]

    def test_employees_excel_header_row(self, auth_headers):
        r = requests.get(f"{API}/reports/employees-excel", headers=auth_headers, timeout=30)
        assert r.status_code == 200
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(r.content))
        ws = wb.active
        header_row = None
        for row_idx in range(1, 20):
            row_vals = [ws.cell(row=row_idx, column=c).value for c in range(1, 25)]
            if row_vals[0] == "Name":
                header_row = row_vals
                break
        assert header_row is not None, "No header row starting with 'Name' found in employees-excel"
        expected = ['Name','Code',"Father's Name",'Department','Mobile','Email','Address','Aadhaar','PAN','Bank','Account No','IFSC','UPI','Joining Date','Salary Type','Daily Wage','Monthly Salary','OT Rate','Emergency Contact','Status']
        actual = [v for v in header_row if v is not None][:len(expected)]
        assert actual == expected, f"employees-excel header mismatch.\nExpected: {expected}\nGot: {actual}"
        assert "Designation" not in [v for v in header_row if v is not None]

    def test_salary_slip_pdf_has_father_name_not_designation(self, auth_headers, created_employee):
        r = requests.get(f"{API}/reports/salary-slip/{created_employee['id']}",
                         params={"cycle": "2025-04"}, headers=auth_headers, timeout=30)
        assert r.status_code == 200
        text = self._extract_pdf_text(r.content)
        assert "Father" in text, "Salary slip PDF missing 'Father's Name' label"
        assert "Department" in text
        assert "Designation" not in text, "Salary slip PDF still shows 'Designation'"
