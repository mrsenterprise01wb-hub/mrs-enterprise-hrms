from dotenv import load_dotenv
from pathlib import Path

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

import os
import io
import uuid
import base64
import logging
from datetime import datetime, timezone, date, timedelta
from typing import List, Optional, Literal

import jwt
import bcrypt
from fastapi import FastAPI, APIRouter, HTTPException, Depends, Request, UploadFile, File, Form, Response
from fastapi.responses import StreamingResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, Field, ConfigDict, EmailStr

# PDF and Excel
from reportlab.lib.pagesizes import A4, letter, landscape
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm, cm
from reportlab.platypus import (
    SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, Image as RLImage,
    PageBreak
)
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
from openpyxl.drawing.image import Image as XLImage

# -------- MongoDB --------
mongo_url = os.environ['MONGO_URL']
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ['DB_NAME']]

UPLOADS_DIR = ROOT_DIR / "uploads"
PHOTOS_DIR = UPLOADS_DIR / "photos"
DOCS_DIR = UPLOADS_DIR / "documents"
LOGO_DIR = UPLOADS_DIR / "logo"
SIG_DIR = UPLOADS_DIR / "signature"
PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
DOCS_DIR.mkdir(parents=True, exist_ok=True)
LOGO_DIR.mkdir(parents=True, exist_ok=True)
SIG_DIR.mkdir(parents=True, exist_ok=True)
LOGO_PATH = LOGO_DIR / "mrs_logo.jpeg"
SIG_PATH = SIG_DIR / "signature.png"

# -------- App --------
app = FastAPI(title="MRS Enterprise HRMS")
api_router = APIRouter(prefix="/api")

# Serve uploads
app.mount("/api/uploads", StaticFiles(directory=str(UPLOADS_DIR)), name="uploads")

# -------- Auth Utils --------
JWT_ALGORITHM = "HS256"

def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

def verify_password(plain: str, hashed: str) -> bool:
    return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))

def get_jwt_secret() -> str:
    return os.environ["JWT_SECRET"]

def create_access_token(user_id: str, email: str) -> str:
    payload = {
        "sub": user_id, "email": email,
        "exp": datetime.now(timezone.utc) + timedelta(days=7),
        "type": "access",
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)

async def get_current_user(request: Request) -> dict:
    token = request.cookies.get("access_token")
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:]
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        payload = jwt.decode(token, get_jwt_secret(), algorithms=[JWT_ALGORITHM])
        user = await db.users.find_one({"id": payload["sub"]}, {"_id": 0, "password_hash": 0})
        if not user:
            raise HTTPException(status_code=401, detail="User not found")
        return user
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")

# -------- Models --------
class LoginRequest(BaseModel):
    email: EmailStr
    password: str

class UserOut(BaseModel):
    id: str
    email: str
    name: str
    role: str

class CompanySettings(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: "singleton")
    name: str = "MRS Enterprise"
    address: str = "Malda, West Bengal, India"
    gst_number: str = ""
    phone: str = ""
    email: str = ""
    signatory_name: str = "Sattar Ali"
    signatory_title: str = "Proprietor"
    logo_url: str = "/api/uploads/logo/mrs_logo.jpeg"
    signature_url: str = "/api/uploads/signature/signature.png"
    financial_prefix: str = "MRS"

class EmployeeBase(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str
    employee_code: Optional[str] = ""
    photo_url: Optional[str] = None
    father_name: Optional[str] = ""
    aadhaar: Optional[str] = ""
    pan: Optional[str] = ""
    mobile: Optional[str] = ""
    email: Optional[str] = ""
    address: Optional[str] = ""
    bank_name: Optional[str] = ""
    account_number: Optional[str] = ""
    ifsc: Optional[str] = ""
    upi_id: Optional[str] = ""
    joining_date: Optional[str] = None  # ISO date
    department: Optional[str] = ""
    salary_type: Literal["daily", "monthly"] = "daily"
    daily_wage: float = 0.0
    monthly_salary: float = 0.0
    overtime_rate: float = 0.0  # per hour
    emergency_contact_name: Optional[str] = ""
    emergency_contact_phone: Optional[str] = ""
    status: Literal["active", "inactive"] = "active"
    documents: dict = Field(default_factory=dict)  # {aadhaar_doc, pan_doc, passbook_doc}

class EmployeeCreate(EmployeeBase):
    pass

class Employee(EmployeeBase):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

ATT_STATUSES = ["present", "absent", "half_day", "leave", "weekly_off", "holiday"]

class AttendanceRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    employee_id: str
    date: str  # YYYY-MM-DD
    status: Literal["present", "absent", "half_day", "leave", "weekly_off", "holiday"] = "present"
    overtime_hours: float = 0.0
    remarks: Optional[str] = ""

class AttendanceUpsert(BaseModel):
    employee_id: str
    date: str
    status: Literal["present", "absent", "half_day", "leave", "weekly_off", "holiday"]
    overtime_hours: float = 0.0
    remarks: Optional[str] = ""

class TransactionCreate(BaseModel):
    employee_id: str
    amount: float
    date: str
    type: Literal["advance", "bonus", "deduction", "payment"]
    notes: Optional[str] = ""

class Transaction(TransactionCreate):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

# -------- Payroll Cycle Helpers --------
def get_cycle_bounds(reference: date) -> tuple[date, date, str]:
    """Given any date, return (start, end, label) for cycle 24 -> 23.
    If reference day >= 24: cycle starts on 24th of same month, ends 23rd next month.
    Else: cycle starts on 24th of previous month, ends 23rd of this month.
    Label = e.g. "Feb 24 - Mar 23, 2026"
    """
    if reference.day >= 24:
        start = date(reference.year, reference.month, 24)
    else:
        prev_month = reference.month - 1 or 12
        prev_year = reference.year if reference.month != 1 else reference.year - 1
        start = date(prev_year, prev_month, 24)
    # end is 23rd of next month
    next_month = start.month + 1 if start.month < 12 else 1
    next_year = start.year if start.month < 12 else start.year + 1
    end = date(next_year, next_month, 23)
    label = f"{start.strftime('%b %d')} - {end.strftime('%b %d, %Y')}"
    return start, end, label

def parse_cycle_key(cycle_key: str) -> tuple[date, date, str]:
    """cycle_key format: YYYY-MM (represents the month where the cycle STARTS on 24th)."""
    y, m = cycle_key.split("-")
    start = date(int(y), int(m), 24)
    return get_cycle_bounds(start)

def cycle_key_for(reference: date) -> str:
    start, _, _ = get_cycle_bounds(reference)
    return f"{start.year}-{start.month:02d}"

# -------- Startup --------
@app.on_event("startup")
async def startup():
    # Seed admin
    admin_email = os.environ.get("ADMIN_EMAIL", "admin@mrsenterprise.com").lower()
    admin_password = os.environ.get("ADMIN_PASSWORD", "admin123")
    existing = await db.users.find_one({"email": admin_email})
    if not existing:
        await db.users.insert_one({
            "id": str(uuid.uuid4()),
            "email": admin_email,
            "password_hash": hash_password(admin_password),
            "name": "Administrator",
            "role": "admin",
            "created_at": datetime.now(timezone.utc).isoformat(),
        })
    else:
        if not verify_password(admin_password, existing["password_hash"]):
            await db.users.update_one({"email": admin_email}, {"$set": {"password_hash": hash_password(admin_password)}})

    # Seed company settings
    cs = await db.company_settings.find_one({"id": "singleton"})
    if not cs:
        await db.company_settings.insert_one(CompanySettings().model_dump())
    else:
        # Ensure signature_url + updated signatory defaults exist for older records
        update = {}
        if not cs.get("signature_url"):
            update["signature_url"] = "/api/uploads/signature/signature.png"
        if cs.get("signatory_name") in (None, "", "Authorized Signatory"):
            update["signatory_name"] = "Sattar Ali"
        if update:
            await db.company_settings.update_one({"id": "singleton"}, {"$set": update})

    # Indexes
    try:
        await db.users.create_index("email", unique=True)
        await db.employees.create_index("id", unique=True)
        await db.attendance.create_index([("employee_id", 1), ("date", 1)], unique=True)
        await db.transactions.create_index([("employee_id", 1), ("date", 1)])
    except Exception as e:
        logging.warning(f"Index creation issue: {e}")

    # One-time migration: legacy `fathers_name` -> `father_name` so old VPS data shows up.
    try:
        legacy = await db.employees.find({"fathers_name": {"$exists": True}}, {"_id": 0}).to_list(100000)
        migrated = 0
        for emp in legacy:
            fn = (emp.get("fathers_name") or "").strip()
            update = {"$unset": {"fathers_name": ""}}
            if fn and not (emp.get("father_name") or "").strip():
                update["$set"] = {"father_name": fn}
            await db.employees.update_one({"id": emp["id"]}, update)
            migrated += 1
        if migrated:
            logging.info(f"Migrated legacy fathers_name on {migrated} employees")
    except Exception as e:
        logging.warning(f"father_name migration issue: {e}")

    # One-time migration: if GSTIN is embedded in address, extract into gst_number field.
    try:
        cs = await db.company_settings.find_one({"id": "singleton"})
        if cs:
            addr = (cs.get("address") or "").strip()
            gst_existing = (cs.get("gst_number") or "").strip()
            import re as _re
            m = _re.search(r"GSTIN\s*[:\-]?\s*([0-9A-Z]{15})", addr, _re.IGNORECASE)
            updates = {}
            if m and not gst_existing:
                updates["gst_number"] = m.group(1).upper()
            if m:
                # Clean address: remove "GSTIN: <gst>" and any leading punctuation/spaces/commas
                cleaned = _re.sub(r"GSTIN\s*[:\-]?\s*[0-9A-Za-z]{15}\s*[,·\-]?\s*", "", addr, flags=_re.IGNORECASE).strip(" ,-·")
                if cleaned and cleaned != addr:
                    updates["address"] = cleaned
            if updates:
                await db.company_settings.update_one({"id": "singleton"}, {"$set": updates})
                logging.info(f"Migrated GST from address: {updates}")
    except Exception as e:
        logging.warning(f"GST migration issue: {e}")

@app.on_event("shutdown")
async def shutdown():
    client.close()

# ==============================
# AUTH ROUTES
# ==============================
@api_router.post("/auth/login")
async def login(payload: LoginRequest, response: Response):
    email = payload.email.lower()
    user = await db.users.find_one({"email": email})
    if not user or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    token = create_access_token(user["id"], user["email"])
    response.set_cookie(
        key="access_token", value=token, httponly=True, secure=False,
        samesite="lax", max_age=7 * 24 * 3600, path="/"
    )
    return {
        "token": token,
        "user": {"id": user["id"], "email": user["email"], "name": user["name"], "role": user["role"]},
    }

@api_router.post("/auth/logout")
async def logout(response: Response):
    response.delete_cookie("access_token", path="/")
    return {"success": True}

@api_router.get("/auth/me")
async def me(user=Depends(get_current_user)):
    return user

# ==============================
# COMPANY SETTINGS
# ==============================
@api_router.get("/settings")
async def get_settings(user=Depends(get_current_user)):
    cs = await db.company_settings.find_one({"id": "singleton"}, {"_id": 0})
    return cs or CompanySettings().model_dump()

@api_router.put("/settings")
async def update_settings(payload: CompanySettings, user=Depends(get_current_user)):
    data = payload.model_dump()
    data["id"] = "singleton"
    await db.company_settings.update_one({"id": "singleton"}, {"$set": data}, upsert=True)
    return data

@api_router.post("/settings/signature")
async def upload_signature(file: UploadFile = File(...), user=Depends(get_current_user)):
    ext = (file.filename or "sig.png").split(".")[-1].lower()
    if ext not in ("png", "jpg", "jpeg", "webp"):
        raise HTTPException(400, "Only image files allowed")
    dest = SIG_DIR / f"signature.{ext}"
    # Remove other sig files
    for p in SIG_DIR.glob("signature.*"):
        try: p.unlink()
        except Exception: pass
    contents = await file.read()
    Path(dest).write_bytes(contents)
    signature_url = f"/api/uploads/signature/{dest.name}"
    await db.company_settings.update_one({"id": "singleton"}, {"$set": {"signature_url": signature_url}}, upsert=True)
    return {"signature_url": signature_url}

@api_router.post("/settings/logo")
async def upload_logo(file: UploadFile = File(...), user=Depends(get_current_user)):
    ext = (file.filename or "logo.png").split(".")[-1].lower()
    if ext not in ("png", "jpg", "jpeg", "webp"):
        raise HTTPException(400, "Only image files allowed")
    dest = LOGO_DIR / f"mrs_logo.{ext}"
    for p in LOGO_DIR.glob("mrs_logo.*"):
        try: p.unlink()
        except Exception: pass
    contents = await file.read()
    Path(dest).write_bytes(contents)
    logo_url = f"/api/uploads/logo/{dest.name}"
    await db.company_settings.update_one({"id": "singleton"}, {"$set": {"logo_url": logo_url}}, upsert=True)
    return {"logo_url": logo_url}

# ==============================
# EMPLOYEE ROUTES
# ==============================
@api_router.post("/employees", response_model=Employee)
async def create_employee(payload: EmployeeCreate, user=Depends(get_current_user)):
    emp = Employee(**payload.model_dump())
    doc = emp.model_dump()
    await db.employees.insert_one(doc)
    return emp

@api_router.get("/employees", response_model=List[Employee])
async def list_employees(user=Depends(get_current_user)):
    docs = await db.employees.find({}, {"_id": 0}).sort("created_at", -1).to_list(1000)
    return docs

@api_router.get("/employees/{emp_id}", response_model=Employee)
async def get_employee(emp_id: str, user=Depends(get_current_user)):
    emp = await db.employees.find_one({"id": emp_id}, {"_id": 0})
    if not emp:
        raise HTTPException(404, "Employee not found")
    return emp

@api_router.put("/employees/{emp_id}", response_model=Employee)
async def update_employee(emp_id: str, payload: EmployeeCreate, user=Depends(get_current_user)):
    existing = await db.employees.find_one({"id": emp_id}, {"_id": 0})
    if not existing:
        raise HTTPException(404, "Employee not found")
    updated = {**existing, **payload.model_dump()}
    await db.employees.update_one({"id": emp_id}, {"$set": updated})
    return updated

@api_router.delete("/employees/{emp_id}")
async def delete_employee(emp_id: str, user=Depends(get_current_user)):
    res = await db.employees.delete_one({"id": emp_id})
    if res.deleted_count == 0:
        raise HTTPException(404, "Employee not found")
    return {"success": True}

@api_router.post("/employees/{emp_id}/photo")
async def upload_photo(emp_id: str, file: UploadFile = File(...), user=Depends(get_current_user)):
    existing = await db.employees.find_one({"id": emp_id})
    if not existing:
        raise HTTPException(404, "Employee not found")
    ext = (file.filename or "photo.jpg").split(".")[-1].lower()
    if ext not in ("jpg", "jpeg", "png", "webp"):
        ext = "jpg"
    filename = f"{emp_id}.{ext}"
    dest = PHOTOS_DIR / filename
    contents = await file.read()
    Path(dest).write_bytes(contents)
    photo_url = f"/api/uploads/photos/{filename}"
    await db.employees.update_one({"id": emp_id}, {"$set": {"photo_url": photo_url}})
    return {"photo_url": photo_url}

@api_router.post("/employees/{emp_id}/document")
async def upload_document(
    emp_id: str,
    kind: str = Form(...),  # aadhaar | pan | passbook | other
    file: UploadFile = File(...),
    user=Depends(get_current_user),
):
    existing = await db.employees.find_one({"id": emp_id})
    if not existing:
        raise HTTPException(404, "Employee not found")
    if kind not in ("aadhaar", "pan", "passbook", "other"):
        raise HTTPException(400, "Invalid document kind")
    ext = (file.filename or "doc.jpg").split(".")[-1].lower()
    if ext not in ("jpg", "jpeg", "png", "webp", "pdf"):
        raise HTTPException(400, "Only images and PDFs are allowed")
    filename = f"{emp_id}_{kind}.{ext}"
    dest = DOCS_DIR / filename
    contents = await file.read()
    Path(dest).write_bytes(contents)
    doc_url = f"/api/uploads/documents/{filename}"
    docs = existing.get("documents") or {}
    docs[kind] = {"url": doc_url, "filename": file.filename, "uploaded_at": datetime.now(timezone.utc).isoformat()}
    await db.employees.update_one({"id": emp_id}, {"$set": {"documents": docs}})
    return {"kind": kind, "url": doc_url}

@api_router.delete("/employees/{emp_id}/document/{kind}")
async def delete_document(emp_id: str, kind: str, user=Depends(get_current_user)):
    existing = await db.employees.find_one({"id": emp_id})
    if not existing:
        raise HTTPException(404, "Employee not found")
    docs = existing.get("documents") or {}
    if kind in docs:
        info = docs.pop(kind)
        # try delete file
        try:
            fname = info.get("url", "").split("/")[-1]
            (DOCS_DIR / fname).unlink(missing_ok=True)
        except Exception:
            pass
        await db.employees.update_one({"id": emp_id}, {"$set": {"documents": docs}})
    return {"success": True}

# ==============================
# ATTENDANCE
# ==============================
@api_router.post("/attendance")
async def upsert_attendance(payload: AttendanceUpsert, user=Depends(get_current_user)):
    key = {"employee_id": payload.employee_id, "date": payload.date}
    doc = payload.model_dump()
    doc["id"] = doc.get("id") or str(uuid.uuid4())
    await db.attendance.update_one(key, {"$set": doc}, upsert=True)
    return doc

@api_router.post("/attendance/bulk")
async def bulk_attendance(payload: List[AttendanceUpsert], user=Depends(get_current_user)):
    for a in payload:
        key = {"employee_id": a.employee_id, "date": a.date}
        doc = a.model_dump()
        doc["id"] = str(uuid.uuid4())
        await db.attendance.update_one(key, {"$set": doc}, upsert=True)
    return {"count": len(payload)}

@api_router.get("/attendance")
async def get_attendance(
    employee_id: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    user=Depends(get_current_user),
):
    q = {}
    if employee_id:
        q["employee_id"] = employee_id
    if start and end:
        q["date"] = {"$gte": start, "$lte": end}
    docs = await db.attendance.find(q, {"_id": 0}).to_list(10000)
    return docs

# ==============================
# TRANSACTIONS (Advance / Bonus / Deduction / Payment)
# ==============================
@api_router.post("/transactions", response_model=Transaction)
async def create_transaction(payload: TransactionCreate, user=Depends(get_current_user)):
    tx = Transaction(**payload.model_dump())
    await db.transactions.insert_one(tx.model_dump())
    return tx

@api_router.get("/transactions", response_model=List[Transaction])
async def list_transactions(
    employee_id: Optional[str] = None,
    type: Optional[str] = None,
    start: Optional[str] = None,
    end: Optional[str] = None,
    user=Depends(get_current_user),
):
    q = {}
    if employee_id: q["employee_id"] = employee_id
    if type: q["type"] = type
    if start and end: q["date"] = {"$gte": start, "$lte": end}
    docs = await db.transactions.find(q, {"_id": 0}).sort("date", -1).to_list(10000)
    return docs

@api_router.delete("/transactions/{tx_id}")
async def delete_transaction(tx_id: str, user=Depends(get_current_user)):
    res = await db.transactions.delete_one({"id": tx_id})
    if res.deleted_count == 0:
        raise HTTPException(404, "Transaction not found")
    return {"success": True}

# ==============================
# PAYROLL
# ==============================
async def compute_payroll_for_employee(emp: dict, start: date, end: date) -> dict:
    """Compute payroll for one employee for a given cycle range."""
    start_s, end_s = start.isoformat(), end.isoformat()

    # Attendance
    att = await db.attendance.find(
        {"employee_id": emp["id"], "date": {"$gte": start_s, "$lte": end_s}}, {"_id": 0}
    ).to_list(1000)
    present = sum(1 for a in att if a["status"] == "present")
    half = sum(1 for a in att if a["status"] == "half_day")
    absent = sum(1 for a in att if a["status"] == "absent")
    leave = sum(1 for a in att if a["status"] == "leave")
    weekly_off = sum(1 for a in att if a["status"] == "weekly_off")
    holiday = sum(1 for a in att if a["status"] == "holiday")
    ot_hours = sum(float(a.get("overtime_hours", 0) or 0) for a in att)

    # Salary calculation
    daily_wage = float(emp.get("daily_wage") or 0)
    monthly_salary = float(emp.get("monthly_salary") or 0)
    # For monthly salary employees, derive per-day rate over the cycle length
    cycle_days = (end - start).days + 1
    if emp.get("salary_type") == "monthly":
        per_day = monthly_salary / cycle_days if cycle_days > 0 else 0
    else:
        per_day = daily_wage
    # Paid days = Present + 0.5 * Half Day + Weekly Off + Holiday
    effective_days = present + 0.5 * half + weekly_off + holiday
    earned = round(per_day * effective_days, 2)

    ot_rate = float(emp.get("overtime_rate") or 0)
    overtime_amount = round(ot_hours * ot_rate, 2)

    # Transactions in cycle
    tx = await db.transactions.find(
        {"employee_id": emp["id"], "date": {"$gte": start_s, "$lte": end_s}}, {"_id": 0}
    ).to_list(1000)
    bonus = sum(float(t["amount"]) for t in tx if t["type"] == "bonus")
    deductions = sum(float(t["amount"]) for t in tx if t["type"] == "deduction")
    advances = sum(float(t["amount"]) for t in tx if t["type"] == "advance")
    payments = sum(float(t["amount"]) for t in tx if t["type"] == "payment")

    gross = round(earned + overtime_amount + bonus, 2)
    net_payable = round(gross - deductions - advances, 2)
    remaining_balance = round(net_payable - payments, 2)

    return {
        "employee_id": emp["id"],
        "employee_name": emp["name"],
        "employee_code": emp.get("employee_code", ""),
        "father_name": emp.get("father_name", ""),
        "department": emp.get("department", ""),
        "salary_type": emp.get("salary_type"),
        "per_day": round(per_day, 2),
        "present": present,
        "half_day": half,
        "absent": absent,
        "leave": leave,
        "weekly_off": weekly_off,
        "holiday": holiday,
        "effective_days": effective_days,
        "overtime_hours": ot_hours,
        "overtime_amount": overtime_amount,
        "earned": earned,
        "bonus": bonus,
        "deductions": deductions,
        "advances": advances,
        "gross": gross,
        "net_payable": net_payable,
        "payments_made": payments,
        "remaining_balance": remaining_balance,
    }

@api_router.get("/payroll")
async def payroll(cycle: Optional[str] = None, user=Depends(get_current_user)):
    """cycle format: YYYY-MM (month when cycle starts on 24th). Defaults to current cycle."""
    if cycle:
        start, end, label = parse_cycle_key(cycle)
    else:
        start, end, label = get_cycle_bounds(date.today())
    employees = await db.employees.find({"status": "active"}, {"_id": 0}).to_list(1000)
    rows = []
    for emp in employees:
        rows.append(await compute_payroll_for_employee(emp, start, end))
    totals = {
        "gross": round(sum(r["gross"] for r in rows), 2),
        "deductions": round(sum(r["deductions"] for r in rows), 2),
        "advances": round(sum(r["advances"] for r in rows), 2),
        "net_payable": round(sum(r["net_payable"] for r in rows), 2),
        "remaining_balance": round(sum(r["remaining_balance"] for r in rows), 2),
    }
    return {
        "cycle": cycle_key_for(start),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "label": label,
        "rows": rows,
        "totals": totals,
    }

@api_router.get("/payroll/employee/{emp_id}")
async def payroll_for_employee(emp_id: str, cycle: Optional[str] = None, user=Depends(get_current_user)):
    if cycle:
        start, end, label = parse_cycle_key(cycle)
    else:
        start, end, label = get_cycle_bounds(date.today())
    emp = await db.employees.find_one({"id": emp_id}, {"_id": 0})
    if not emp:
        raise HTTPException(404, "Employee not found")
    row = await compute_payroll_for_employee(emp, start, end)
    return {
        "cycle": cycle_key_for(start), "start": start.isoformat(), "end": end.isoformat(),
        "label": label, "employee": emp, "payroll": row,
    }

class AutoPayRequest(BaseModel):
    cycle: Optional[str] = None
    employee_ids: Optional[List[str]] = None  # None => all active
    notes: Optional[str] = ""

@api_router.post("/payroll/auto-pay")
async def auto_pay(payload: AutoPayRequest, user=Depends(get_current_user)):
    """Auto-create payment transactions to clear remaining balance for the given cycle."""
    if payload.cycle:
        start, end, label = parse_cycle_key(payload.cycle)
    else:
        start, end, label = get_cycle_bounds(date.today())
    query = {"status": "active"}
    if payload.employee_ids:
        query["id"] = {"$in": payload.employee_ids}
    employees = await db.employees.find(query, {"_id": 0}).to_list(1000)

    paid = []
    total_paid = 0.0
    today = date.today().isoformat()
    end_date_iso = end.isoformat()
    payment_date = today if today >= start.isoformat() and today <= end_date_iso else end_date_iso
    for emp in employees:
        r = await compute_payroll_for_employee(emp, start, end)
        if r["remaining_balance"] <= 0:
            continue
        tx = Transaction(
            employee_id=emp["id"],
            amount=r["remaining_balance"],
            date=payment_date,
            type="payment",
            notes=payload.notes or f"Auto payment for cycle {label}",
        )
        await db.transactions.insert_one(tx.model_dump())
        paid.append({
            "employee_id": emp["id"],
            "employee_name": emp["name"],
            "amount": r["remaining_balance"],
        })
        total_paid += r["remaining_balance"]
    return {
        "cycle_label": label,
        "total_paid": round(total_paid, 2),
        "count": len(paid),
        "payments": paid,
    }

# ==============================
# DASHBOARD
# ==============================
@api_router.get("/dashboard")
async def dashboard(user=Depends(get_current_user)):
    today = date.today().isoformat()
    total_emp = await db.employees.count_documents({})
    active_emp = await db.employees.count_documents({"status": "active"})
    todays_att = await db.attendance.find({"date": today}, {"_id": 0}).to_list(1000)
    present = sum(1 for a in todays_att if a["status"] == "present")
    absent = sum(1 for a in todays_att if a["status"] == "absent")
    half = sum(1 for a in todays_att if a["status"] == "half_day")
    leave = sum(1 for a in todays_att if a["status"] == "leave")
    weekly_off = sum(1 for a in todays_att if a["status"] == "weekly_off")
    holiday = sum(1 for a in todays_att if a["status"] == "holiday")

    start, end, label = get_cycle_bounds(date.today())
    employees = await db.employees.find({"status": "active"}, {"_id": 0}).to_list(1000)
    total_gross = 0.0
    total_payable = 0.0
    total_remaining = 0.0
    total_advance = 0.0
    for emp in employees:
        r = await compute_payroll_for_employee(emp, start, end)
        total_gross += r["gross"]
        total_payable += r["net_payable"]
        total_remaining += r["remaining_balance"]
        total_advance += r["advances"]

    return {
        "total_employees": total_emp,
        "active_employees": active_emp,
        "today": {
            "present": present, "absent": absent, "half_day": half,
            "leave": leave, "weekly_off": weekly_off, "holiday": holiday,
            "date": today,
        },
        "cycle": {"label": label, "start": start.isoformat(), "end": end.isoformat()},
        "cycle_totals": {
            "gross": round(total_gross, 2),
            "net_payable": round(total_payable, 2),
            "remaining_balance": round(total_remaining, 2),
            "advance_balance": round(total_advance, 2),
        },
    }

# ==============================
# BACKUP & RESTORE
# ==============================
@api_router.get("/backup")
async def backup_data(user=Depends(get_current_user)):
    """Return full snapshot of employees, attendance, transactions, settings."""
    employees = await db.employees.find({}, {"_id": 0}).to_list(10000)
    attendance = await db.attendance.find({}, {"_id": 0}).to_list(100000)
    transactions = await db.transactions.find({}, {"_id": 0}).to_list(100000)
    settings = await db.company_settings.find_one({"id": "singleton"}, {"_id": 0}) or {}
    return {
        "meta": {
            "app": "MRS Enterprise HRMS",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "version": 1,
        },
        "employees": employees,
        "attendance": attendance,
        "transactions": transactions,
        "settings": settings,
    }

class RestorePayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    employees: List[dict] = Field(default_factory=list)
    attendance: List[dict] = Field(default_factory=list)
    transactions: List[dict] = Field(default_factory=list)
    settings: dict = Field(default_factory=dict)

@api_router.post("/restore")
async def restore_data(payload: RestorePayload, user=Depends(get_current_user)):
    """Upsert employees/attendance/transactions and replace settings from backup file."""
    counts = {"employees": 0, "attendance": 0, "transactions": 0}
    for emp in payload.employees:
        if not emp.get("id"): continue
        await db.employees.update_one({"id": emp["id"]}, {"$set": emp}, upsert=True)
        counts["employees"] += 1
    for a in payload.attendance:
        if not a.get("employee_id") or not a.get("date"): continue
        await db.attendance.update_one(
            {"employee_id": a["employee_id"], "date": a["date"]},
            {"$set": a}, upsert=True
        )
        counts["attendance"] += 1
    for t in payload.transactions:
        if not t.get("id"): continue
        await db.transactions.update_one({"id": t["id"]}, {"$set": t}, upsert=True)
        counts["transactions"] += 1
    if payload.settings:
        s = {**payload.settings, "id": "singleton"}
        await db.company_settings.update_one({"id": "singleton"}, {"$set": s}, upsert=True)
    return {"restored": counts}

# ==============================
# PDF & EXCEL GENERATION
# ==============================
def _draw_footer_canvas(canvas, doc_obj, company: dict):
    """Draws the footer at the bottom of every page — always aligned to bottom margin."""
    canvas.saveState()
    page_w, page_h = doc_obj.pagesize
    left = doc_obj.leftMargin
    right = doc_obj.leftMargin + doc_obj.width
    # Divider line at top of footer
    footer_top_y = 45 * mm
    canvas.setStrokeColor(colors.HexColor("#E5E2DC"))
    canvas.setLineWidth(0.6)
    canvas.line(left, footer_top_y, right, footer_top_y)

    # Left side: Company logo + company info (same logo as header)
    badge_size = 16 * mm
    badge_x = left
    badge_y = footer_top_y - badge_size - 2 * mm
    logo_path = _find_logo_path()
    logo_drawn = False
    if logo_path:
        try:
            canvas.drawImage(str(logo_path), badge_x, badge_y, width=badge_size, height=badge_size,
                             mask="auto", preserveAspectRatio=True)
            logo_drawn = True
        except Exception:
            logo_drawn = False
    if not logo_drawn:
        canvas.setFillColor(NAVY)
        canvas.rect(badge_x, badge_y, badge_size, badge_size, fill=1, stroke=0)
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 8)
        canvas.drawCentredString(badge_x + badge_size / 2, badge_y + badge_size / 2 - 2, "MRS")

    text_x = badge_x + badge_size + 4 * mm
    canvas.setFillColor(NAVY)
    canvas.setFont("Helvetica-Bold", 11)
    canvas.drawString(text_x, badge_y + badge_size - 4 * mm, company.get("name", "MRS Enterprise"))
    canvas.setFillColor(SUBTLE)
    canvas.setFont("Helvetica", 9)
    addr_line = company.get("address", "")
    gst = (company.get("gst_number") or "").strip()
    if gst:
        addr_line = f"GSTIN: {gst}  ·  {addr_line}"
    canvas.drawString(text_x, badge_y + badge_size - 9 * mm, addr_line)

    # Right side: Signature image + line + name + title
    sig_w = 55 * mm
    sig_x_right = right
    sig_x_left = sig_x_right - sig_w
    sig_top_y = footer_top_y - 4 * mm

    # Signature image
    sig_file = None
    for ext in ("png", "jpg", "jpeg", "webp"):
        p = SIG_DIR / f"signature.{ext}"
        if p.exists():
            sig_file = str(p); break
    if sig_file:
        try:
            canvas.drawImage(sig_file, sig_x_left, sig_top_y - 18 * mm, width=sig_w, height=18 * mm, mask="auto", preserveAspectRatio=True)
        except Exception:
            pass

    # Underline
    canvas.setStrokeColor(INK)
    canvas.setLineWidth(0.8)
    line_y = sig_top_y - 19 * mm
    canvas.line(sig_x_left, line_y, sig_x_right, line_y)

    # Signatory name
    canvas.setFillColor(INK)
    canvas.setFont("Helvetica-Bold", 11)
    canvas.drawCentredString((sig_x_left + sig_x_right) / 2, line_y - 5 * mm, company.get("signatory_name", "Sattar Ali"))
    canvas.setFillColor(SUBTLE)
    canvas.setFont("Helvetica", 9)
    canvas.drawCentredString((sig_x_left + sig_x_right) / 2, line_y - 9 * mm, company.get("signatory_title", "Proprietor"))

    # Bottom gold band
    band_h = 2.5 * mm
    canvas.setFillColor(GOLD)
    canvas.rect(0, 0, page_w, band_h, fill=1, stroke=0)
    canvas.restoreState()

def _footer_callback(company: dict):
    return lambda c, d: _draw_footer_canvas(c, d, company)

def _find_logo_path():
    # Try any uploaded/seeded logo variant
    for ext in ("jpeg", "jpg", "png", "webp"):
        p = LOGO_DIR / f"mrs_logo.{ext}"
        if p.exists():
            return p
    return None

def _get_logo_flowable(width_mm=25):
    p = _find_logo_path()
    if p:
        try:
            return RLImage(str(p), width=width_mm * mm, height=width_mm * mm)
        except Exception:
            return None
    return None

def _get_signature_flowable(width_mm=45, height_mm=18):
    # Find any signature file
    for ext in ("png", "jpg", "jpeg", "webp"):
        p = SIG_DIR / f"signature.{ext}"
        if p.exists():
            try:
                return RLImage(str(p), width=width_mm * mm, height=height_mm * mm)
            except Exception:
                continue
    return None

# Brand palette for PDF
NAVY = colors.HexColor("#0F1D42")
NAVY_LIGHT = colors.HexColor("#E8EBF5")
GOLD = colors.HexColor("#C59B27")
GOLD_LIGHT = colors.HexColor("#FBF2D7")
INK = colors.HexColor("#111111")
SUBTLE = colors.HexColor("#6B7280")
ROW_ALT = colors.HexColor("#F8F9FB")

def _build_header(company: dict, title: str, cycle_label: str = ""):
    styles = getSampleStyleSheet()
    company_style = ParagraphStyle(
        "c_big", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=26, textColor=NAVY, leading=30, spaceAfter=1
    )
    addr_style = ParagraphStyle(
        "addr", parent=styles["Normal"], fontSize=9.5,
        textColor=SUBTLE, spaceAfter=6
    )
    title_style = ParagraphStyle(
        "t_big", parent=styles["Normal"], fontName="Helvetica-Bold",
        fontSize=18, textColor=NAVY, leading=22, spaceBefore=6
    )
    gen_style = ParagraphStyle(
        "gen", parent=styles["Normal"], fontSize=9,
        textColor=SUBTLE
    )
    accent = ParagraphStyle(
        "a", parent=styles["Normal"], fontSize=9.5,
        textColor=GOLD, fontName="Helvetica-Bold"
    )

    logo = _get_logo_flowable(32)
    addr_text = company.get("address", "") or ""
    gst = (company.get("gst_number") or "").strip()
    if gst:
        addr_text = f"GSTIN: {gst}  ·  {addr_text}"
    right_cells = [
        [Paragraph(company.get("name", "MRS ENTERPRISE").upper(), company_style)],
        [Paragraph(addr_text, addr_style)],
        [Paragraph(title.upper(), title_style)],
    ]
    if cycle_label:
        right_cells.append([Paragraph(f"Payroll Period: {cycle_label}", accent)])
    right_cells.append([Paragraph(
        f"<font face='Helvetica-Bold' color='#0F1D42'>Generated On:</font> {datetime.now().strftime('%d %b %Y, %I:%M %p')}",
        gen_style)])

    right_tbl = Table(right_cells, colWidths=[None])
    right_tbl.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))

    if logo:
        header_tbl = Table([[logo, right_tbl]], colWidths=[42 * mm, None])
    else:
        header_tbl = Table([[right_tbl]])
    header_tbl.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))

    # Combined header with a gold divider + navy accent line, rendered as full-width bars via canvas would be cleaner,
    # but the divider inside the wrapped table doesn't span full width reliably — return just the header content.
    return header_tbl

def _build_footer(company: dict):
    styles = getSampleStyleSheet()
    small_bold = ParagraphStyle(
        "sb", parent=styles["Normal"], fontSize=10.5,
        textColor=NAVY, fontName="Helvetica-Bold"
    )
    small = ParagraphStyle(
        "s", parent=styles["Normal"], fontSize=9,
        textColor=SUBTLE
    )
    sig_name = ParagraphStyle(
        "sn", parent=styles["Normal"], fontSize=11,
        fontName="Helvetica-Bold", textColor=INK, alignment=TA_CENTER
    )
    sig_title = ParagraphStyle(
        "st", parent=styles["Normal"], fontSize=9,
        textColor=SUBTLE, alignment=TA_CENTER
    )

    # Building icon: use a simple filled circle with white "building" glyph — replaced with a Table cell colored badge
    left_col = Table(
        [[
            Table(
                [[Paragraph("<font color='white'><b>MRS</b></font>", small_bold)]],
                colWidths=[15 * mm], rowHeights=[15 * mm]
            ),
            Table(
                [[Paragraph(company.get("name", "MRS Enterprise"), small_bold)],
                 [Paragraph(company.get("address", ""), small)]],
                colWidths=[None]
            ),
        ]],
        colWidths=[17 * mm, None]
    )
    left_col.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BACKGROUND", (0, 0), (0, 0), NAVY),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("ALIGN", (0, 0), (0, 0), "CENTER"),
    ]))

    sig_img = _get_signature_flowable(50, 20)
    if sig_img:
        sig_rows = [
            [sig_img],
            [Table([[""]], colWidths=[55 * mm], rowHeights=[0.6],
                   style=TableStyle([("BACKGROUND", (0, 0), (-1, -1), INK)]))],
            [Paragraph(company.get("signatory_name", "Sattar Ali"), sig_name)],
            [Paragraph(company.get("signatory_title", "Proprietor"), sig_title)],
        ]
    else:
        sig_rows = [
            [Spacer(1, 12)],
            [Table([[""]], colWidths=[55 * mm], rowHeights=[0.6],
                   style=TableStyle([("BACKGROUND", (0, 0), (-1, -1), INK)]))],
            [Paragraph(company.get("signatory_name", "Sattar Ali"), sig_name)],
            [Paragraph(company.get("signatory_title", "Proprietor"), sig_title)],
        ]
    right_col = Table(sig_rows, colWidths=[55 * mm])
    right_col.setStyle(TableStyle([
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))

    divider = Table([[""]], colWidths=[None], rowHeights=[0.6])
    divider.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#E5E2DC"))]))

    footer_row = Table(
        [[left_col, right_col]],
        colWidths=[None, 60 * mm],
    )
    footer_row.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 12),
    ]))

    gold_band = Table([[""]], colWidths=[None], rowHeights=[2.5])
    gold_band.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), GOLD)]))

    outer = Table(
        [[divider], [footer_row], [Spacer(1, 10)], [gold_band]],
        colWidths=[None]
    )
    outer.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    return outer

async def _get_company():
    cs = await db.company_settings.find_one({"id": "singleton"}, {"_id": 0})
    return cs or CompanySettings().model_dump()

def _fmt_inr(v):
    try:
        return f"Rs. {float(v):,.2f}"
    except Exception:
        return str(v)

@api_router.get("/reports/salary-slip/{emp_id}")
async def salary_slip_pdf(emp_id: str, cycle: Optional[str] = None, user=Depends(get_current_user)):
    if cycle:
        start, end, label = parse_cycle_key(cycle)
    else:
        start, end, label = get_cycle_bounds(date.today())
    emp = await db.employees.find_one({"id": emp_id}, {"_id": 0})
    if not emp:
        raise HTTPException(404, "Employee not found")
    payroll = await compute_payroll_for_employee(emp, start, end)
    company = await _get_company()

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=18*mm, rightMargin=18*mm, topMargin=15*mm, bottomMargin=55*mm)
    story = []
    styles = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=styles["Normal"], fontSize=9)
    label_style = ParagraphStyle("l", parent=styles["Normal"], fontSize=8, textColor=colors.HexColor("#666666"))

    story.append(_build_header(company, "Salary Slip", label))
    story.append(Spacer(1, 14))

    # Employee info table
    emp_info = [
        [Paragraph("Employee Code", label_style), Paragraph(emp.get("employee_code","") or "-", body),
         Paragraph("Employee Name", label_style), Paragraph(emp["name"], body)],
        [Paragraph("Father's Name", label_style), Paragraph(emp.get("father_name","") or "-", body),
         Paragraph("Department", label_style), Paragraph(emp.get("department",""), body)],
        [Paragraph("Mobile", label_style), Paragraph(emp.get("mobile",""), body),
         Paragraph("Joining Date", label_style), Paragraph(emp.get("joining_date","") or "", body)],
        [Paragraph("Bank", label_style), Paragraph(f"{emp.get('bank_name','')} - {emp.get('account_number','')}", body),
         Paragraph("IFSC", label_style), Paragraph(emp.get("ifsc",""), body)],
        [Paragraph("PAN", label_style), Paragraph(emp.get("pan",""), body),
         Paragraph("Aadhaar", label_style), Paragraph(emp.get("aadhaar",""), body)],
    ]
    t = Table(emp_info, colWidths=[35*mm, 55*mm, 35*mm, 45*mm])
    t.setStyle(TableStyle([
        ("BOX", (0,0), (-1,-1), 0.5, colors.HexColor("#E5E2DC")),
        ("INNERGRID", (0,0), (-1,-1), 0.25, colors.HexColor("#E5E2DC")),
        ("BACKGROUND", (0,0), (-1,-1), colors.HexColor("#FDFDF9")),
        ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
        ("LEFTPADDING", (0,0), (-1,-1), 6),
        ("RIGHTPADDING", (0,0), (-1,-1), 6),
        ("TOPPADDING", (0,0), (-1,-1), 5),
        ("BOTTOMPADDING", (0,0), (-1,-1), 5),
    ]))
    story.append(t)
    story.append(Spacer(1, 12))

    # Attendance summary
    att_hdr = ParagraphStyle("ath", parent=styles["Normal"], fontSize=10, fontName="Helvetica-Bold", textColor=colors.HexColor("#111111"))
    story.append(Paragraph("Attendance Summary", att_hdr))
    story.append(Spacer(1, 4))
    att_data = [
        ["Present", "Half Day", "Absent", "Leave", "Wk Off", "Holiday", "OT (hrs)"],
        [payroll["present"], payroll["half_day"], payroll["absent"], payroll["leave"], payroll["weekly_off"], payroll["holiday"], payroll["overtime_hours"]],
    ]
    at = Table(att_data, colWidths=[24*mm]*7)
    at.setStyle(TableStyle([
        ("BOX", (0,0), (-1,-1), 0.5, colors.HexColor("#E5E2DC")),
        ("INNERGRID", (0,0), (-1,-1), 0.25, colors.HexColor("#E5E2DC")),
        ("BACKGROUND", (0,0), (-1,0), colors.HexColor("#FDFDF9")),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),
        ("FONTSIZE", (0,0), (-1,-1), 9),
        ("ALIGN", (0,0), (-1,-1), "CENTER"),
        ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
        ("TOPPADDING", (0,0), (-1,-1), 5),
        ("BOTTOMPADDING", (0,0), (-1,-1), 5),
    ]))
    story.append(at)
    story.append(Spacer(1, 12))

    # Earnings & Deductions
    story.append(Paragraph("Earnings & Deductions", att_hdr))
    story.append(Spacer(1, 4))
    ed = [
        ["Description", "Amount"],
        [f"Earned Salary ({payroll['effective_days']} days x {_fmt_inr(payroll['per_day'])})", _fmt_inr(payroll["earned"])],
        [f"Overtime ({payroll['overtime_hours']} hrs)", _fmt_inr(payroll["overtime_amount"])],
        ["Bonus", _fmt_inr(payroll["bonus"])],
        ["Gross Salary", _fmt_inr(payroll["gross"])],
        ["Advances", _fmt_inr(payroll["advances"])],
        ["Deductions", _fmt_inr(payroll["deductions"])],
        ["Net Payable", _fmt_inr(payroll["net_payable"])],
        ["Payments Made", _fmt_inr(payroll["payments_made"])],
        ["Remaining Balance", _fmt_inr(payroll["remaining_balance"])],
    ]
    edt = Table(ed, colWidths=[110*mm, 60*mm])
    edt.setStyle(TableStyle([
        ("BOX", (0,0), (-1,-1), 0.5, colors.HexColor("#E5E2DC")),
        ("INNERGRID", (0,0), (-1,-1), 0.25, colors.HexColor("#E5E2DC")),
        ("BACKGROUND", (0,0), (-1,0), colors.HexColor("#FDFDF9")),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),
        ("BACKGROUND", (0,4), (-1,4), colors.HexColor("#FEF3C7")),
        ("BACKGROUND", (0,7), (-1,7), colors.HexColor("#FEF3C7")),
        ("BACKGROUND", (0,9), (-1,9), colors.HexColor("#DCFCE7")),
        ("FONTNAME", (0,4), (-1,4), "Helvetica-Bold"),
        ("FONTNAME", (0,7), (-1,7), "Helvetica-Bold"),
        ("FONTNAME", (0,9), (-1,9), "Helvetica-Bold"),
        ("ALIGN", (1,0), (1,-1), "RIGHT"),
        ("FONTSIZE", (0,0), (-1,-1), 9),
        ("TOPPADDING", (0,0), (-1,-1), 5),
        ("BOTTOMPADDING", (0,0), (-1,-1), 5),
    ]))
    story.append(edt)

    doc.build(story, onFirstPage=_footer_callback(company), onLaterPages=_footer_callback(company))
    buffer.seek(0)
    return StreamingResponse(
        buffer, media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="salary_slip_{emp["name"].replace(" ","_")}.pdf"'}
    )

@api_router.get("/reports/payroll-pdf")
async def payroll_report_pdf(cycle: Optional[str] = None, user=Depends(get_current_user)):
    if cycle:
        start, end, label = parse_cycle_key(cycle)
    else:
        start, end, label = get_cycle_bounds(date.today())
    employees = await db.employees.find({"status": "active"}, {"_id": 0}).to_list(1000)
    company = await _get_company()

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), leftMargin=15*mm, rightMargin=15*mm, topMargin=15*mm, bottomMargin=55*mm)
    story = []
    story.append(_build_header(company, "Payroll Report", label))
    story.append(Spacer(1, 14))

    header = ["Employee", "Code", "Father's Name", "Department", "Present", "Half", "Abs", "Leave", "OT hrs", "Earned", "Bonus", "Ded.", "Adv.", "Net", "Remain"]
    data = [header]
    totals = {"earned":0,"bonus":0,"ded":0,"adv":0,"net":0,"remain":0}
    for emp in employees:
        r = await compute_payroll_for_employee(emp, start, end)
        data.append([
            r["employee_name"], emp.get("employee_code","") or "-",
            emp.get("father_name","") or "-", r.get("department",""),
            r["present"], r["half_day"], r["absent"], r["leave"],
            r["overtime_hours"], _fmt_inr(r["earned"]), _fmt_inr(r["bonus"]),
            _fmt_inr(r["deductions"]), _fmt_inr(r["advances"]),
            _fmt_inr(r["net_payable"]), _fmt_inr(r["remaining_balance"])
        ])
        totals["earned"] += r["earned"]
        totals["bonus"] += r["bonus"]
        totals["ded"] += r["deductions"]
        totals["adv"] += r["advances"]
        totals["net"] += r["net_payable"]
        totals["remain"] += r["remaining_balance"]

    data.append([
        "TOTALS","","","","","","","","",
        _fmt_inr(totals["earned"]), _fmt_inr(totals["bonus"]),
        _fmt_inr(totals["ded"]), _fmt_inr(totals["adv"]),
        _fmt_inr(totals["net"]), _fmt_inr(totals["remain"])
    ])

    tbl = Table(data, repeatRows=1)
    style_cmds = [
        ("BOX", (0,0), (-1,-1), 0.6, NAVY),
        ("INNERGRID", (0,0), (-1,-1), 0.25, colors.HexColor("#D8DBE4")),
        ("BACKGROUND", (0,0), (-1,0), NAVY),
        ("TEXTCOLOR", (0,0), (-1,0), colors.white),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),
        ("BACKGROUND", (0,-1), (-1,-1), GOLD_LIGHT),
        ("FONTNAME", (0,-1), (-1,-1), "Helvetica-Bold"),
        ("FONTSIZE", (0,0), (-1,-1), 7.8),
        ("ALIGN", (4,1), (-1,-1), "RIGHT"),
        ("ALIGN", (0,0), (3,-1), "LEFT"),
        ("TOPPADDING", (0,0), (-1,-1), 5),
        ("BOTTOMPADDING", (0,0), (-1,-1), 5),
        ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
    ]
    for i in range(1, len(data) - 1):
        if i % 2 == 0:
            style_cmds.append(("BACKGROUND", (0, i), (-1, i), ROW_ALT))
    tbl.setStyle(TableStyle(style_cmds))
    story.append(tbl)
    doc.build(story, onFirstPage=_footer_callback(company), onLaterPages=_footer_callback(company))
    buffer.seek(0)
    return StreamingResponse(buffer, media_type="application/pdf",
                             headers={"Content-Disposition": f'inline; filename="payroll_report_{cycle_key_for(start)}.pdf"'})

@api_router.get("/reports/employees-pdf")
async def employees_report_pdf(user=Depends(get_current_user)):
    employees = await db.employees.find({}, {"_id": 0}).sort("created_at", -1).to_list(1000)
    company = await _get_company()
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), leftMargin=15*mm, rightMargin=15*mm, topMargin=15*mm, bottomMargin=55*mm)
    story = []
    story.append(_build_header(company, "Worker Information Report"))
    story.append(Spacer(1, 14))

    header = ["Name", "Code", "Father's Name", "Department", "Mobile", "Aadhaar", "PAN", "Bank / A/C", "IFSC", "Wage"]
    data = [header]
    for e in employees:
        wage = f"{_fmt_inr(e.get('daily_wage') or 0)}/day" if e.get("salary_type") == "daily" else f"{_fmt_inr(e.get('monthly_salary') or 0)}/mo"
        data.append([
            e.get("name",""), e.get("employee_code","") or "-",
            e.get("father_name","") or "-", e.get("department",""),
            e.get("mobile",""),
            e.get("aadhaar",""), e.get("pan",""),
            f"{e.get('bank_name','')}\n{e.get('account_number','')}",
            e.get("ifsc",""), wage
        ])
    col_widths = [30*mm, 20*mm, 32*mm, 24*mm, 24*mm, 28*mm, 22*mm, 40*mm, 22*mm, 26*mm]
    tbl = Table(data, repeatRows=1, colWidths=col_widths)
    style_cmds = [
        ("BOX", (0,0), (-1,-1), 0.6, NAVY),
        ("INNERGRID", (0,0), (-1,-1), 0.25, colors.HexColor("#D8DBE4")),
        ("BACKGROUND", (0,0), (-1,0), NAVY),
        ("TEXTCOLOR", (0,0), (-1,0), colors.white),
        ("FONTNAME", (0,0), (-1,0), "Helvetica-Bold"),
        ("FONTSIZE", (0,0), (-1,0), 8.5),
        ("FONTSIZE", (0,1), (-1,-1), 8),
        ("VALIGN", (0,0), (-1,-1), "MIDDLE"),
        ("TOPPADDING", (0,0), (-1,-1), 7),
        ("BOTTOMPADDING", (0,0), (-1,-1), 7),
        ("LEFTPADDING", (0,0), (-1,-1), 6),
        ("RIGHTPADDING", (0,0), (-1,-1), 6),
    ]
    for i in range(1, len(data)):
        if i % 2 == 0:
            style_cmds.append(("BACKGROUND", (0, i), (-1, i), ROW_ALT))
    tbl.setStyle(TableStyle(style_cmds))
    story.append(tbl)
    doc.build(story, onFirstPage=_footer_callback(company), onLaterPages=_footer_callback(company))
    buffer.seek(0)
    return StreamingResponse(buffer, media_type="application/pdf",
                             headers={"Content-Disposition": 'inline; filename="employees_report.pdf"'})

@api_router.get("/reports/payroll-excel")
async def payroll_excel(cycle: Optional[str] = None, user=Depends(get_current_user)):
    if cycle:
        start, end, label = parse_cycle_key(cycle)
    else:
        start, end, label = get_cycle_bounds(date.today())
    employees = await db.employees.find({"status": "active"}, {"_id": 0}).to_list(1000)
    company = await _get_company()

    wb = Workbook()
    ws = wb.active
    ws.title = "Payroll"
    gold = PatternFill(start_color="C59B27", end_color="C59B27", fill_type="solid")
    dark = PatternFill(start_color="111111", end_color="111111", fill_type="solid")
    white_bold = Font(color="FFFFFF", bold=True)
    bold = Font(bold=True)
    thin = Border(left=Side(style='thin', color="CCCCCC"), right=Side(style='thin', color="CCCCCC"),
                  top=Side(style='thin', color="CCCCCC"), bottom=Side(style='thin', color="CCCCCC"))

    # Insert logo
    if _find_logo_path():
        try:
            img = XLImage(str(_find_logo_path()))
            img.width = 60; img.height = 60
            ws.add_image(img, "A1")
        except Exception:
            pass

    ws["C1"] = company.get("name", "MRS Enterprise")
    ws["C1"].font = Font(bold=True, size=16)
    ws["C2"] = company.get("address", "")
    ws["C3"] = "Payroll Report"
    ws["C3"].font = Font(bold=True, size=13, color="C59B27")
    ws["C4"] = f"Period: {label}"
    ws["C5"] = f"Generated: {datetime.now().strftime('%d %b %Y')}"

    header = ["Employee","Code","Father's Name","Department","Present","Half","Absent","Leave","OT hrs","Earned","OT Amt","Bonus","Gross","Deductions","Advances","Net Payable","Payments","Remaining"]
    ws.append([])
    ws.append([])
    ws.append(header)
    header_row = ws.max_row
    for col_idx, _ in enumerate(header, start=1):
        c = ws.cell(row=header_row, column=col_idx)
        c.fill = dark; c.font = white_bold; c.alignment = Alignment(horizontal="center")
        c.border = thin

    totals = {"earned":0,"otamt":0,"bonus":0,"gross":0,"ded":0,"adv":0,"net":0,"pay":0,"rem":0}
    for emp in employees:
        r = await compute_payroll_for_employee(emp, start, end)
        row = [
            r["employee_name"], emp.get("employee_code","") or "-",
            emp.get("father_name","") or "-", emp.get("department",""),
            r["present"], r["half_day"], r["absent"], r["leave"],
            r["overtime_hours"], r["earned"], r["overtime_amount"], r["bonus"],
            r["gross"], r["deductions"], r["advances"], r["net_payable"],
            r["payments_made"], r["remaining_balance"],
        ]
        ws.append(row)
        for c in ws[ws.max_row]:
            c.border = thin
        totals["earned"] += r["earned"]; totals["otamt"] += r["overtime_amount"]
        totals["bonus"] += r["bonus"]; totals["gross"] += r["gross"]
        totals["ded"] += r["deductions"]; totals["adv"] += r["advances"]
        totals["net"] += r["net_payable"]; totals["pay"] += r["payments_made"]
        totals["rem"] += r["remaining_balance"]

    ws.append(["TOTAL","","","","","","","","",totals["earned"],totals["otamt"],totals["bonus"],totals["gross"],totals["ded"],totals["adv"],totals["net"],totals["pay"],totals["rem"]])
    for c in ws[ws.max_row]:
        c.font = bold; c.fill = gold; c.border = thin

    # width
    for col_idx, _ in enumerate(header, start=1):
        ws.column_dimensions[chr(64 + col_idx)].width = 15

    # Signature
    ws.append([])
    ws.append([])
    ws.append(["", "", "", "", "", "", "", "", "", "", "", "", "", "", "_______________________"])
    ws.append(["", "", "", "", "", "", "", "", "", "", "", "", "", "", company.get("signatory_name","Authorized Signature")])
    ws.append(["", "", "", "", "", "", "", "", "", "", "", "", "", "", company.get("signatory_title","")])

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="payroll_{cycle_key_for(start)}.xlsx"'}
    )

@api_router.get("/reports/employees-excel")
async def employees_excel(user=Depends(get_current_user)):
    employees = await db.employees.find({}, {"_id": 0}).sort("created_at", -1).to_list(1000)
    company = await _get_company()
    wb = Workbook(); ws = wb.active; ws.title = "Employees"
    dark = PatternFill(start_color="111111", end_color="111111", fill_type="solid")
    white_bold = Font(color="FFFFFF", bold=True)

    if _find_logo_path():
        try:
            img = XLImage(str(_find_logo_path()))
            img.width = 60; img.height = 60
            ws.add_image(img, "A1")
        except Exception:
            pass
    ws["C1"] = company.get("name", "MRS Enterprise")
    ws["C1"].font = Font(bold=True, size=16)
    ws["C2"] = "Worker Information Report"
    ws["C2"].font = Font(bold=True, size=13, color="C59B27")
    ws["C3"] = f"Generated: {datetime.now().strftime('%d %b %Y')}"

    header = ["Name","Code","Father's Name","Department","Mobile","Email","Address","Aadhaar","PAN","Bank","Account No","IFSC","UPI","Joining Date","Salary Type","Daily Wage","Monthly Salary","OT Rate","Emergency Contact","Status"]
    ws.append([]); ws.append([]); ws.append(header)
    r_hdr = ws.max_row
    for i,_ in enumerate(header, start=1):
        c = ws.cell(row=r_hdr, column=i); c.fill = dark; c.font = white_bold
    for e in employees:
        ws.append([
            e.get("name",""), e.get("employee_code","") or "-",
            e.get("father_name","") or "-", e.get("department",""),
            e.get("mobile",""), e.get("email",""), e.get("address",""),
            e.get("aadhaar",""), e.get("pan",""), e.get("bank_name",""),
            e.get("account_number",""), e.get("ifsc",""), e.get("upi_id",""),
            e.get("joining_date",""),
            e.get("salary_type",""), e.get("daily_wage",0), e.get("monthly_salary",0),
            e.get("overtime_rate",0),
            f"{e.get('emergency_contact_name','')} ({e.get('emergency_contact_phone','')})",
            e.get("status",""),
        ])
    for col_idx in range(1, len(header)+1):
        ws.column_dimensions[chr(64+col_idx)].width = 18
    ws.append([]); ws.append([]); ws.append(["", "", "", "", "", "", "", "", "", "", "", "", "_______________________"])
    ws.append(["", "", "", "", "", "", "", "", "", "", "", "", company.get("signatory_name","Authorized Signature")])
    buffer = io.BytesIO(); wb.save(buffer); buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="employees.xlsx"'}
    )

@api_router.get("/reports/attendance-monthly-pdf")
async def attendance_monthly_pdf(cycle: Optional[str] = None, user=Depends(get_current_user)):
    """Monthly Attendance Calendar PDF (24-23 cycle). Columns: employee + each day + summary totals."""
    if cycle:
        start, end, label = parse_cycle_key(cycle)
    else:
        start, end, label = get_cycle_bounds(date.today())

    employees = await db.employees.find({"status": "active"}, {"_id": 0}).sort("created_at", 1).to_list(1000)
    att_docs = await db.attendance.find(
        {"date": {"$gte": start.isoformat(), "$lte": end.isoformat()}},
        {"_id": 0}
    ).to_list(100000)
    att_map: dict[tuple[str, str], str] = {}
    for a in att_docs:
        att_map[(a["employee_id"], a["date"])] = a.get("status", "")

    # Count of present-ish employees per day (Present + 0.5 * Half Day, rounded down)
    active_ids = {e["id"] for e in employees}
    daily_count: dict[str, int] = {}
    for a in att_docs:
        if a.get("employee_id") not in active_ids:
            continue
        st = a.get("status")
        if st == "present":
            daily_count[a["date"]] = daily_count.get(a["date"], 0) + 1
        elif st == "half_day":
            # count half days as 1 present headcount for labor present tally
            daily_count[a["date"]] = daily_count.get(a["date"], 0) + 1

    company = await _get_company()

    # Build day list
    days: list[date] = []
    d = start
    while d <= end:
        days.append(d)
        d = d + timedelta(days=1)

    def short(s: str) -> str:
        return {"present": "P", "absent": "A", "half_day": "H", "leave": "L",
                "weekly_off": "WO", "holiday": "HO"}.get(s, "")

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4),
                            leftMargin=10*mm, rightMargin=10*mm,
                            topMargin=12*mm, bottomMargin=55*mm)
    story = []
    story.append(_build_header(company, "Monthly Attendance Report", label))
    story.append(Spacer(1, 10))

    # Header rows:
    #   Row 0 (data[0]): "Labour Count" + daily counts + summary titles row header
    #   Row 1 (data[1]): "Employee" + day numbers + P/A/H/L/WO/HO/WD
    count_row = ["Labour Count"] + [str(daily_count.get(dt.isoformat(), 0)) for dt in days] + ["", "", "", "", "", "", ""]
    hdr_days = [d.strftime("%d") for d in days]
    header = ["Employee"] + hdr_days + ["P", "A", "H", "L", "WO", "HO", "WD"]
    data = [count_row, header]

    # Totals accumulator
    grand = {"present": 0, "absent": 0, "half_day": 0, "leave": 0,
             "weekly_off": 0, "holiday": 0, "wd": 0}

    for emp in employees:
        row = [emp.get("name", "")]
        c = {"present": 0, "absent": 0, "half_day": 0, "leave": 0,
             "weekly_off": 0, "holiday": 0}
        for dt in days:
            st = att_map.get((emp["id"], dt.isoformat()), "")
            row.append(short(st))
            if st in c:
                c[st] += 1
        # Working Days = Present + Half(0.5) — count present as full, half as 0.5
        wd = c["present"] + 0.5 * c["half_day"]
        wd_str = str(int(wd)) if wd == int(wd) else f"{wd:.1f}"
        row += [c["present"], c["absent"], c["half_day"], c["leave"],
                c["weekly_off"], c["holiday"], wd_str]
        data.append(row)
        for k in c:
            grand[k] += c[k]
        grand["wd"] += wd

    # TOTAL row
    wd_t = grand["wd"]
    wd_t_str = str(int(wd_t)) if wd_t == int(wd_t) else f"{wd_t:.1f}"
    total_row = ["TOTAL"] + [""] * len(days) + [
        grand["present"], grand["absent"], grand["half_day"],
        grand["leave"], grand["weekly_off"], grand["holiday"], wd_t_str
    ]
    data.append(total_row)

    # Column widths: fit landscape A4 (~277mm usable)
    page_usable = landscape(A4)[0] - 20 * mm   # minus margins
    name_w = 32 * mm
    summary_w = 9 * mm
    summary_count = 7
    day_total_w = page_usable - name_w - summary_count * summary_w
    day_w = day_total_w / max(len(days), 1)
    col_widths = [name_w] + [day_w] * len(days) + [summary_w] * summary_count

    tbl = Table(data, repeatRows=2, colWidths=col_widths)
    style_cmds = [
        ("BOX", (0, 0), (-1, -1), 0.6, NAVY),
        ("INNERGRID", (0, 0), (-1, -1), 0.2, colors.HexColor("#D8DBE4")),
        # Row 0 = Labour Count row (gold band)
        ("BACKGROUND", (0, 0), (-1, 0), GOLD),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 7),
        # Row 1 = Column header row (navy)
        ("BACKGROUND", (0, 1), (-1, 1), NAVY),
        ("TEXTCOLOR", (0, 1), (-1, 1), colors.white),
        ("FONTNAME", (0, 1), (-1, 1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 1), (-1, 1), 7),
        ("FONTSIZE", (0, 2), (-1, -1), 6.5),
        ("ALIGN", (1, 0), (-1, -1), "CENTER"),
        ("ALIGN", (0, 0), (0, -1), "LEFT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
        # TOTAL row
        ("BACKGROUND", (0, -1), (-1, -1), GOLD_LIGHT),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        # Summary columns tinted (data rows only)
        ("BACKGROUND", (-7, 2), (-1, -2), colors.HexColor("#F2F5FA")),
    ]
    # Alt row background for day block (skip the 2 header rows + TOTAL row)
    for i in range(2, len(data) - 1):
        if i % 2 == 0:
            style_cmds.append(("BACKGROUND", (0, i), (len(days), i), ROW_ALT))
    # Color-code status cells
    color_map = {
        "P": colors.HexColor("#DCFCE7"),
        "A": colors.HexColor("#FEE2E2"),
        "H": colors.HexColor("#FEF3C7"),
        "L": colors.HexColor("#DBEAFE"),
        "WO": colors.HexColor("#E2E8F0"),
        "HO": colors.HexColor("#EDE9FE"),
    }
    for row_idx in range(2, len(data) - 1):
        for col_idx in range(1, len(days) + 1):
            cell_val = data[row_idx][col_idx]
            if cell_val in color_map:
                style_cmds.append(("BACKGROUND", (col_idx, row_idx), (col_idx, row_idx), color_map[cell_val]))

    tbl.setStyle(TableStyle(style_cmds))
    story.append(tbl)

    # Legend
    story.append(Spacer(1, 8))
    legend_data = [[
        "Legend:",
        "P — Present", "A — Absent", "H — Half Day",
        "L — Leave", "WO — Weekly Off", "HO — Holiday", "WD — Working Days"
    ]]
    legend = Table(legend_data, colWidths=[18 * mm, 28 * mm, 28 * mm, 28 * mm, 28 * mm, 32 * mm, 30 * mm, 36 * mm])
    legend.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("TEXTCOLOR", (0, 0), (0, 0), NAVY),
        ("FONTNAME", (0, 0), (0, 0), "Helvetica-Bold"),
        ("TEXTCOLOR", (1, 0), (-1, -1), SUBTLE),
        ("ALIGN", (0, 0), (-1, -1), "LEFT"),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    story.append(legend)

    # Prepared By
    story.append(Spacer(1, 12))
    prep_style = ParagraphStyle("prep", fontSize=9, textColor=SUBTLE, fontName="Helvetica-Bold")
    story.append(Paragraph(f"Prepared By: {company.get('name', 'MRS Enterprise')} HRMS", prep_style))

    doc.build(story, onFirstPage=_footer_callback(company), onLaterPages=_footer_callback(company))
    buffer.seek(0)
    return StreamingResponse(
        buffer, media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="attendance_{cycle_key_for(start)}.pdf"'}
    )

@api_router.get("/reports/attendance-monthly-excel")
async def attendance_monthly_excel(cycle: Optional[str] = None, user=Depends(get_current_user)):
    """Monthly Attendance Calendar Excel export (24-23 cycle)."""
    if cycle:
        start, end, label = parse_cycle_key(cycle)
    else:
        start, end, label = get_cycle_bounds(date.today())

    employees = await db.employees.find({"status": "active"}, {"_id": 0}).sort("created_at", 1).to_list(1000)
    att_docs = await db.attendance.find(
        {"date": {"$gte": start.isoformat(), "$lte": end.isoformat()}},
        {"_id": 0}
    ).to_list(100000)
    att_map: dict[tuple[str, str], str] = {}
    for a in att_docs:
        att_map[(a["employee_id"], a["date"])] = a.get("status", "")
    company = await _get_company()

    # Daily head count (Present + Half Day)
    active_ids = {e["id"] for e in employees}
    daily_count: dict[str, int] = {}
    for a in att_docs:
        if a.get("employee_id") not in active_ids:
            continue
        if a.get("status") in ("present", "half_day"):
            daily_count[a["date"]] = daily_count.get(a["date"], 0) + 1

    days: list[date] = []
    d = start
    while d <= end:
        days.append(d)
        d = d + timedelta(days=1)

    def short(s: str) -> str:
        return {"present": "P", "absent": "A", "half_day": "H", "leave": "L",
                "weekly_off": "WO", "holiday": "HO"}.get(s, "")

    wb = Workbook()
    ws = wb.active
    ws.title = "Attendance"

    dark = PatternFill(start_color="0F1D42", end_color="0F1D42", fill_type="solid")
    gold = PatternFill(start_color="C59B27", end_color="C59B27", fill_type="solid")
    gold_light = PatternFill(start_color="FBF2D7", end_color="FBF2D7", fill_type="solid")
    white_bold = Font(color="FFFFFF", bold=True, size=10)
    bold = Font(bold=True)
    thin = Border(
        left=Side(style='thin', color="CCCCCC"), right=Side(style='thin', color="CCCCCC"),
        top=Side(style='thin', color="CCCCCC"), bottom=Side(style='thin', color="CCCCCC")
    )
    status_fills = {
        "P": PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid"),
        "A": PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid"),
        "H": PatternFill(start_color="FEF3C7", end_color="FEF3C7", fill_type="solid"),
        "L": PatternFill(start_color="DBEAFE", end_color="DBEAFE", fill_type="solid"),
        "WO": PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid"),
        "HO": PatternFill(start_color="EDE9FE", end_color="EDE9FE", fill_type="solid"),
    }

    # Logo + company header
    if _find_logo_path():
        try:
            img = XLImage(str(_find_logo_path()))
            img.width = 64; img.height = 64
            ws.add_image(img, "A1")
        except Exception:
            pass
    ws["C1"] = company.get("name", "MRS Enterprise")
    ws["C1"].font = Font(bold=True, size=16, color="0F1D42")
    ws["C2"] = company.get("address", "")
    ws["C2"].font = Font(size=10, color="555555")
    ws["C3"] = "Monthly Attendance Report"
    ws["C3"].font = Font(bold=True, size=13, color="C59B27")
    ws["C4"] = f"Period: {label}"
    ws["C4"].font = Font(bold=True, size=10)
    ws["C5"] = f"Generated: {datetime.now().strftime('%d %b %Y, %I:%M %p')}"
    ws["C5"].font = Font(size=9, color="666666")

    ws.append([])
    ws.append([])

    # Labour Count row (gold band)
    count_header = ["Labour Count"] + [daily_count.get(d.isoformat(), 0) for d in days] + ["", "", "", "", "", "", ""]
    ws.append(count_header)
    count_row_idx = ws.max_row
    for col_idx in range(1, len(count_header) + 1):
        c = ws.cell(row=count_row_idx, column=col_idx)
        c.fill = gold; c.font = white_bold; c.border = thin
        c.alignment = Alignment(horizontal="center", vertical="center")

    # Column header row
    header = ["Employee"] + [d.strftime("%d-%b") for d in days] + [
        "Present", "Absent", "Half Day", "Leave", "Weekly Off", "Holiday", "Working Days"
    ]
    ws.append(header)
    hdr_row = ws.max_row
    for col_idx in range(1, len(header) + 1):
        c = ws.cell(row=hdr_row, column=col_idx)
        c.fill = dark; c.font = white_bold; c.border = thin
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    grand = {"present": 0, "absent": 0, "half_day": 0, "leave": 0,
             "weekly_off": 0, "holiday": 0, "wd": 0.0}

    for emp in employees:
        c_counts = {"present": 0, "absent": 0, "half_day": 0, "leave": 0,
                    "weekly_off": 0, "holiday": 0}
        row_vals = [emp.get("name", "")]
        for dt in days:
            st = att_map.get((emp["id"], dt.isoformat()), "")
            row_vals.append(short(st))
            if st in c_counts:
                c_counts[st] += 1
        wd = c_counts["present"] + 0.5 * c_counts["half_day"]
        row_vals += [
            c_counts["present"], c_counts["absent"], c_counts["half_day"],
            c_counts["leave"], c_counts["weekly_off"], c_counts["holiday"], wd
        ]
        ws.append(row_vals)
        r = ws.max_row
        # Styling
        for col_idx in range(1, len(row_vals) + 1):
            cell = ws.cell(row=r, column=col_idx)
            cell.border = thin
            if 2 <= col_idx <= len(days) + 1:
                cell.alignment = Alignment(horizontal="center", vertical="center")
                val = cell.value
                if val in status_fills:
                    cell.fill = status_fills[val]
                    cell.font = bold
            elif col_idx > len(days) + 1:
                cell.alignment = Alignment(horizontal="center")
                cell.fill = gold_light
        for k in c_counts:
            grand[k] += c_counts[k]
        grand["wd"] += wd

    # TOTAL row
    ws.append(["TOTAL"] + [""] * len(days) + [
        grand["present"], grand["absent"], grand["half_day"],
        grand["leave"], grand["weekly_off"], grand["holiday"], grand["wd"]
    ])
    r = ws.max_row
    for col_idx in range(1, len(header) + 1):
        c = ws.cell(row=r, column=col_idx)
        c.fill = gold; c.font = bold; c.border = thin
        c.alignment = Alignment(horizontal="center")

    # Column widths
    ws.column_dimensions["A"].width = 24
    for i in range(2, len(days) + 2):
        ws.column_dimensions[ws.cell(row=hdr_row, column=i).column_letter].width = 6
    for i in range(len(days) + 2, len(header) + 1):
        ws.column_dimensions[ws.cell(row=hdr_row, column=i).column_letter].width = 12
    ws.row_dimensions[hdr_row].height = 28

    # Legend
    ws.append([])
    ws.append(["Legend:", "P — Present", "A — Absent", "H — Half Day",
               "L — Leave", "WO — Weekly Off", "HO — Holiday", "WD — Working Days"])
    legend_row = ws.max_row
    ws.cell(row=legend_row, column=1).font = Font(bold=True, color="0F1D42")

    # Prepared By + Signature
    ws.append([])
    ws.append([])
    ws.append([f"Prepared By: {company.get('name', 'MRS Enterprise')} HRMS"])
    ws.cell(row=ws.max_row, column=1).font = Font(bold=True, color="0F1D42")
    ws.append([])
    ws.append([])
    ws.append(["", "", "", "", "", "", "_______________________"])
    ws.append(["", "", "", "", "", "", "Authorized Signature"])
    ws.cell(row=ws.max_row, column=7).font = Font(bold=True)
    ws.append(["", "", "", "", "", "", company.get("signatory_name", "Sattar Ali")])
    ws.append(["", "", "", "", "", "", company.get("signatory_title", "Proprietor")])

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="attendance_{cycle_key_for(start)}.xlsx"'}
    )

@api_router.get("/reports/transactions-pdf")
async def transactions_pdf(
    month: Optional[str] = None,  # YYYY-MM, calendar month
    type: Optional[str] = None,   # advance | bonus | deduction | payment
    user=Depends(get_current_user),
):
    """Monthly transactions report (Advance/Bonus/etc.) by calendar month."""
    # Resolve month bounds (calendar month)
    today = date.today()
    if month:
        y, m = map(int, month.split("-"))
    else:
        y, m = today.year, today.month
    start = date(y, m, 1)
    if m == 12:
        end = date(y + 1, 1, 1) - timedelta(days=1)
    else:
        end = date(y, m + 1, 1) - timedelta(days=1)
    label = start.strftime("%b %Y")

    tx_filter: dict = {"date": {"$gte": start.isoformat(), "$lte": end.isoformat()}}
    if type:
        tx_filter["type"] = type
    txs = await db.transactions.find(tx_filter, {"_id": 0}).sort("date", 1).to_list(100000)
    employees = await db.employees.find({}, {"_id": 0}).to_list(10000)
    emp_name = {e["id"]: e.get("name", "") for e in employees}
    emp_code = {e["id"]: e.get("employee_code", "") for e in employees}

    type_label = {"advance": "Advances", "bonus": "Bonus", "deduction": "Deductions",
                  "payment": "Payments"}.get(type or "", "Transactions")
    company = await _get_company()

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4,
                            leftMargin=12*mm, rightMargin=12*mm,
                            topMargin=12*mm, bottomMargin=55*mm)
    story = [_build_header(company, f"{type_label} Report", label), Spacer(1, 10)]

    header = ["#", "Employee", "Code", "Date", "Type", "Amount (INR)", "Notes"]
    data = [header]
    total = 0.0
    for i, t in enumerate(txs, start=1):
        amt = float(t.get("amount") or 0)
        total += amt
        data.append([
            str(i),
            emp_name.get(t["employee_id"], "—"),
            emp_code.get(t["employee_id"], "") or "—",
            t.get("date", ""),
            (t.get("type") or "").capitalize(),
            f"Rs. {amt:,.2f}",
            t.get("notes", "") or "",
        ])
    data.append(["", "", "", "", "TOTAL", f"Rs. {total:,.2f}", ""])

    col_widths = [10*mm, 42*mm, 22*mm, 22*mm, 22*mm, 28*mm, 40*mm]
    tbl = Table(data, repeatRows=1, colWidths=col_widths)
    style_cmds = [
        ("BOX", (0, 0), (-1, -1), 0.6, NAVY),
        ("INNERGRID", (0, 0), (-1, -1), 0.2, colors.HexColor("#D8DBE4")),
        ("BACKGROUND", (0, 0), (-1, 0), NAVY),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 9),
        ("FONTSIZE", (0, 1), (-1, -1), 8.5),
        ("ALIGN", (5, 0), (5, -1), "RIGHT"),
        ("ALIGN", (0, 0), (0, -1), "CENTER"),
        ("ALIGN", (3, 1), (4, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("BACKGROUND", (0, -1), (-1, -1), GOLD_LIGHT),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
    ]
    for i in range(1, len(data) - 1):
        if i % 2 == 0:
            style_cmds.append(("BACKGROUND", (0, i), (-1, i), ROW_ALT))
    tbl.setStyle(TableStyle(style_cmds))
    story.append(tbl)

    doc.build(story, onFirstPage=_footer_callback(company), onLaterPages=_footer_callback(company))
    buffer.seek(0)
    fname = f"{(type or 'transactions')}_{y}-{m:02d}.pdf"
    return StreamingResponse(buffer, media_type="application/pdf",
                             headers={"Content-Disposition": f'inline; filename="{fname}"'})

@api_router.get("/reports/transactions-excel")
async def transactions_excel(
    month: Optional[str] = None,
    type: Optional[str] = None,
    user=Depends(get_current_user),
):
    today = date.today()
    if month:
        y, m = map(int, month.split("-"))
    else:
        y, m = today.year, today.month
    start = date(y, m, 1)
    if m == 12:
        end = date(y + 1, 1, 1) - timedelta(days=1)
    else:
        end = date(y, m + 1, 1) - timedelta(days=1)
    label = start.strftime("%b %Y")

    tx_filter: dict = {"date": {"$gte": start.isoformat(), "$lte": end.isoformat()}}
    if type:
        tx_filter["type"] = type
    txs = await db.transactions.find(tx_filter, {"_id": 0}).sort("date", 1).to_list(100000)
    employees = await db.employees.find({}, {"_id": 0}).to_list(10000)
    emp_name = {e["id"]: e.get("name", "") for e in employees}
    emp_code = {e["id"]: e.get("employee_code", "") for e in employees}

    company = await _get_company()
    type_label = {"advance": "Advances", "bonus": "Bonus", "deduction": "Deductions",
                  "payment": "Payments"}.get(type or "", "Transactions")

    wb = Workbook()
    ws = wb.active
    ws.title = type_label

    dark = PatternFill(start_color="0F1D42", end_color="0F1D42", fill_type="solid")
    gold = PatternFill(start_color="C59B27", end_color="C59B27", fill_type="solid")
    white_bold = Font(color="FFFFFF", bold=True, size=10)
    bold = Font(bold=True)
    thin = Border(left=Side(style='thin', color="CCCCCC"), right=Side(style='thin', color="CCCCCC"),
                  top=Side(style='thin', color="CCCCCC"), bottom=Side(style='thin', color="CCCCCC"))

    if _find_logo_path():
        try:
            img = XLImage(str(_find_logo_path()))
            img.width = 60; img.height = 60
            ws.add_image(img, "A1")
        except Exception:
            pass

    ws["C1"] = company.get("name", "MRS Enterprise")
    ws["C1"].font = Font(bold=True, size=16, color="0F1D42")
    addr = company.get("address", "")
    gst = (company.get("gst_number") or "").strip()
    ws["C2"] = f"GSTIN: {gst}  ·  {addr}" if gst else addr
    ws["C2"].font = Font(size=10, color="555555")
    ws["C3"] = f"{type_label} Report"
    ws["C3"].font = Font(bold=True, size=13, color="C59B27")
    ws["C4"] = f"Period: {label}"
    ws["C4"].font = Font(bold=True, size=10)
    ws["C5"] = f"Generated: {datetime.now().strftime('%d %b %Y, %I:%M %p')}"
    ws["C5"].font = Font(size=9, color="666666")

    ws.append([])
    ws.append([])

    header = ["#", "Employee", "Code", "Date", "Type", "Amount (INR)", "Notes"]
    ws.append(header)
    hdr_row = ws.max_row
    for col_idx in range(1, len(header) + 1):
        c = ws.cell(row=hdr_row, column=col_idx)
        c.fill = dark; c.font = white_bold; c.border = thin
        c.alignment = Alignment(horizontal="center", vertical="center")

    total = 0.0
    for i, t in enumerate(txs, start=1):
        amt = float(t.get("amount") or 0)
        total += amt
        ws.append([
            i,
            emp_name.get(t["employee_id"], "—"),
            emp_code.get(t["employee_id"], "") or "—",
            t.get("date", ""),
            (t.get("type") or "").capitalize(),
            amt,
            t.get("notes", "") or "",
        ])
        r = ws.max_row
        for col_idx in range(1, len(header) + 1):
            ws.cell(row=r, column=col_idx).border = thin
        ws.cell(row=r, column=6).number_format = '#,##0.00'

    # Total row
    ws.append(["", "", "", "", "TOTAL", total, ""])
    r = ws.max_row
    for col_idx in range(1, len(header) + 1):
        c = ws.cell(row=r, column=col_idx)
        c.fill = gold; c.font = bold; c.border = thin
    ws.cell(row=r, column=6).number_format = '#,##0.00'

    ws.column_dimensions["A"].width = 6
    ws.column_dimensions["B"].width = 24
    ws.column_dimensions["C"].width = 14
    ws.column_dimensions["D"].width = 14
    ws.column_dimensions["E"].width = 12
    ws.column_dimensions["F"].width = 16
    ws.column_dimensions["G"].width = 40

    ws.append([])
    ws.append([f"Prepared By: {company.get('name', 'MRS Enterprise')} HRMS"])
    ws.cell(row=ws.max_row, column=1).font = Font(bold=True, color="0F1D42")
    ws.append([])
    ws.append([])
    ws.append(["", "", "", "", "_______________________"])
    ws.append(["", "", "", "", "Authorized Signature"])
    ws.cell(row=ws.max_row, column=5).font = Font(bold=True)
    ws.append(["", "", "", "", company.get("signatory_name", "Sattar Ali")])
    ws.append(["", "", "", "", company.get("signatory_title", "Proprietor")])

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    fname = f"{(type or 'transactions')}_{y}-{m:02d}.xlsx"
    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'}
    )

# ==============================
# INCLUDE ROUTER + CORS
# ==============================
app.include_router(api_router)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get('CORS_ORIGINS', '*').split(','),
    allow_methods=["*"],
    allow_headers=["*"],
)

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)
