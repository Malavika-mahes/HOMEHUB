import base64
import binascii
import json
import os
import re
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from sqlite3 import Row
from typing import Any
from uuid import uuid4

import jwt
from fastapi import Cookie, Depends, FastAPI, HTTPException, Query, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator
from pwdlib import PasswordHash

from database import get_connection, initialize_database


JWT_ALGORITHM = "HS256"
SESSION_COOKIE = "homehub_session"
SESSION_MINUTES = 30
CHAT_IMAGE_MAX_BYTES = 5 * 1024 * 1024
CHAT_UPLOAD_DIR = Path(os.getenv("HOMEHUB_CHAT_UPLOAD_DIR", Path(__file__).with_name("chat_uploads")))
password_hasher = PasswordHash.recommended()
DEMO_PROPERTY_FIXTURES = (
    (
        "sunroom-on-12th", "Sunroom on 12th", "Apartment", "Kakkanad, Ernakulam",
        28500, 2, 2, "A bright apartment with a balcony, close to everyday neighbourhood conveniences.",
        "Rent Out", 1020, "Semi-furnished",
    ),
    (
        "the-fern-house", "The Fern House", "Independent House",
        "Kowdiar, Thiruvananthapuram", 42000, 3, 2,
        "An independent home with a courtyard and garden space.",
        "Rent Out", 1460, "Semi-furnished",
    ),
    (
        "palm-courtyard-villa", "Palm Courtyard Villa", "Villa",
        "Panampilly Nagar, Kochi", 6800000, 4, 3,
        "A spacious villa with an open terrace and poolside area.",
        "Sell", 2100, "Unfurnished",
    ),
    (
        "greenfield-plot", "Greenfield Plot", "Plot", "Mannuthy, Thrissur",
        3500000, 0, 0,
        "Sample land listing. Verify land title, zoning, and measurements independently.",
        "Sell", 1200, "Not applicable",
    ),
    (
        "little-olive-studio", "Little Olive Studio", "Studio",
        "Calicut Beach, Kozhikode", 16500, 1, 1,
        "A compact studio with an efficient layout and a kitchenette.",
        "Rent Out", 520, "Fully furnished",
    ),
    (
        "the-sunday-place", "The Sunday Place", "Apartment", "Vyttila, Ernakulam",
        32000, 2, 2, "A two-bedroom apartment with a balcony and roomy kitchen.",
        "Rent Out", 1110, "Unfurnished",
    ),
    (
        "mango-tree-cottage", "Mango Tree Cottage", "Independent House",
        "Edappally, Ernakulam", 38000, 3, 2,
        "A family-sized home with a porch and a garden patch.",
        "Rent Out", 1320, "Semi-furnished",
    ),
    (
        "the-pocket-loft", "The Pocket Loft", "Studio",
        "Kazhakkoottam, Thiruvananthapuram", 24000, 1, 1,
        "An airy compact loft with a furnished living area.",
        "Rent Out", 610, "Fully furnished",
    ),
    (
        "garden-view-shared-room", "Garden View Shared Room", "PG & Rental",
        "Palarivattom, Ernakulam", 12500, 1, 1,
        "A private furnished room in a shared rental.",
        "Rent Out", 240, "Fully furnished",
    ),
    (
        "cedar-grove-villa", "Cedar Grove Villa", "Villa", "Kottooli, Kozhikode",
        58000, 3, 3, "A three-bedroom villa with a small garden and balcony.",
        "Rent Out", 1850, "Semi-furnished",
    ),
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    initialize_database()
    bootstrap_admin()
    bootstrap_demo_owner()
    yield


app = FastAPI(
    title="HomeHub API",
    description="A simple starting point for the HomeHub backend.",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type"],
)


class UserCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: str = Field(pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    password: str = Field(min_length=12, max_length=128)
    phone: str | None = Field(default=None, max_length=20)
    whatsapp_number: str | None = Field(default=None, max_length=20)


class LoginRequest(BaseModel):
    email: str = Field(pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    password: str = Field(min_length=1, max_length=128)


class ProfileUpdate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    phone: str | None = Field(default=None, max_length=20)
    whatsapp_number: str | None = Field(default=None, max_length=20)
    email: str = Field(pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    rental_preferences: dict[str, Any] | None = None


class ActiveRoleUpdate(BaseModel):
    active_role: str = Field(pattern="^(buyer|seller|renter)$")


class PasswordUpdate(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)


class InquiryCreate(BaseModel):
    property_id: int
    message: str = Field(min_length=8, max_length=2000)


class ChatMessageCreate(BaseModel):
    body: str = Field(default="", max_length=2000)
    image_data: str | None = Field(default=None, max_length=7_000_000)
    reply_to_message_id: int | None = Field(default=None, gt=0)


class WishlistUpdate(BaseModel):
    property_id: int = Field(gt=0)
    saved: bool


class ListingUpdate(BaseModel):
    title: str = Field(min_length=3, max_length=120)
    price: float = Field(gt=0)
    description: str = Field(max_length=2000)


class ModerationUpdate(BaseModel):
    status: str = Field(pattern="^(Live|Rejected)$")


class ListingStatusUpdate(BaseModel):
    status: str = Field(pattern="^(Live|Sold/Rented)$")


class InquiryStatusUpdate(BaseModel):
    status: str = Field(pattern="^(New|Reviewed|Resolved)$")


class UserAdminUpdate(BaseModel):
    role: str = Field(pattern="^(user|admin)$")
    is_active: bool


class PropertyCreate(BaseModel):
    title: str
    property_type: str
    location: str
    price: float
    bedrooms: int
    bathrooms: int
    description: str = ""
    offer_type: str = "Sell"
    area_value: float | None = None
    area_unit: str = "sq. ft."
    area_sqft: float | None = None
    balconies: int = 0
    floor_number: int | None = None
    price_negotiable: bool = False
    furnishing: str | None = None
    owner_name: str | None = None
    phone: str | None = None
    whatsapp_number: str | None = None
    email: str | None = None
    photos: list[str] = Field(default_factory=list, max_length=5)

    @field_validator("photos")
    @classmethod
    def validate_photos(cls, photos: list[str]) -> list[str]:
        if any(not photo.startswith("data:image/") or len(photo) > 2_100_000 for photo in photos):
            raise ValueError("Photos must be image data URLs no larger than 1.5 MB each.")
        return photos


def get_signing_secret() -> str:
    secret = os.getenv("HOMEHUB_JWT_SECRET", "")
    if len(secret) < 32:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured. Set HOMEHUB_JWT_SECRET to a random secret of at least 32 characters.",
        )
    return secret


def bootstrap_admin() -> None:
    email = os.getenv("HOMEHUB_ADMIN_EMAIL", "").strip().lower()
    password = os.getenv("HOMEHUB_ADMIN_PASSWORD", "")
    if not email and not password:
        return
    if not email or len(password) < 12:
        raise RuntimeError(
            "Admin bootstrap requires both HOMEHUB_ADMIN_EMAIL and HOMEHUB_ADMIN_PASSWORD (at least 12 characters)."
        )
    get_signing_secret()
    with get_connection() as connection:
        existing = connection.execute(
            "SELECT id, role FROM users WHERE email = ? COLLATE NOCASE", (email,)
        ).fetchone()
        if existing:
            if existing["role"] != "admin":
                raise RuntimeError(
                    "HOMEHUB_ADMIN_EMAIL is already registered as a regular user. Choose a different administrator email."
                )
            return
        connection.execute(
            """
            INSERT INTO users (name, email, password_hash, role, account_type)
            VALUES (?, ?, ?, 'admin', 'buyer')
            """,
            ("HomeHub administrator", email, password_hasher.hash(password)),
        )


def bootstrap_demo_owner() -> None:
    email = os.getenv("HOMEHUB_DEMO_OWNER_EMAIL", "").strip().lower()
    password = os.getenv("HOMEHUB_DEMO_OWNER_PASSWORD", "")
    if not email and not password:
        return
    if os.getenv("HOMEHUB_ENV", "").lower() != "development":
        raise RuntimeError("Demo owner bootstrap is available only when HOMEHUB_ENV=development.")
    if not email or len(password) < 12:
        raise RuntimeError(
            "Demo owner bootstrap requires HOMEHUB_DEMO_OWNER_EMAIL and "
            "HOMEHUB_DEMO_OWNER_PASSWORD (at least 12 characters)."
        )
    name = os.getenv("HOMEHUB_DEMO_OWNER_NAME", "HomeHub Development Owner").strip()
    if len(name) < 2:
        raise RuntimeError("HOMEHUB_DEMO_OWNER_NAME must contain at least two characters.")

    with get_connection() as connection:
        owner = connection.execute(
            "SELECT * FROM users WHERE email = ? COLLATE NOCASE", (email,)
        ).fetchone()
        if owner and (owner["role"] == "admin" or not owner["is_active"]):
            raise RuntimeError("The configured demo owner must be an active non-administrator account.")
        if not owner:
            cursor = connection.execute(
                """
                INSERT INTO users (
                    name, email, password_hash, account_type, roles_json, active_role
                )
                VALUES (?, ?, ?, 'seller', '["buyer","seller","renter"]', 'seller')
                """,
                (name, email, password_hasher.hash(password)),
            )
            owner_id = cursor.lastrowid
        else:
            roles = json.loads(owner["roles_json"] or "[]")
            if "seller" not in roles:
                raise RuntimeError("The configured demo owner account must have the seller role.")
            owner_id = owner["id"]
        owner = connection.execute("SELECT * FROM users WHERE id = ?", (owner_id,)).fetchone()

        for fixture in DEMO_PROPERTY_FIXTURES:
            (
                demo_key, title, property_type, location, price, bedrooms, bathrooms,
                description, offer_type, area, furnishing,
            ) = fixture
            existing = connection.execute(
                "SELECT id, user_id FROM properties WHERE demo_key = ?", (demo_key,)
            ).fetchone()
            if existing:
                if existing["user_id"] != owner_id:
                    raise RuntimeError(f"Demo property {demo_key} is assigned to a different owner account.")
                continue
            connection.execute(
                """
                INSERT INTO properties (
                    title, property_type, location, price, bedrooms, bathrooms, description,
                    offer_type, area_value, area_sqft, furnishing, owner_name, email,
                    photos_json, user_id, demo_key, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, 'Live')
                """,
                (
                    title, property_type, location, price, bedrooms, bathrooms, description,
                    offer_type, area, area, furnishing, owner["name"],
                    email, owner_id, demo_key,
                ),
            )
        connection.execute(
            """
            UPDATE properties
            SET user_id = ?, owner_name = ?, email = ?, phone = ?, whatsapp_number = ?
            WHERE user_id IS NULL AND owner_name IS NULL AND email IS NULL
            """,
            (owner_id, owner["name"], email, owner["phone"], owner["whatsapp_number"]),
        )


def public_user(row: Row) -> dict[str, Any]:
    roles = json.loads(row["roles_json"] or "[]")
    if not roles:
        legacy_role = row["account_type"]
        roles = ["renter" if legacy_role == "tenant" else legacy_role]
    return {
        "id": row["id"],
        "name": row["name"],
        "email": row["email"],
        "role": row["role"],
        "account_type": row["account_type"],
        "roles": roles,
        "active_role": row["active_role"] if row["active_role"] in roles else roles[0],
        "rental_preferences": json.loads(row["rental_preferences_json"] or "{}"),
        "phone": row["phone"],
        "whatsapp_number": row["whatsapp_number"],
        "is_active": bool(row["is_active"]),
        "created_at": row["created_at"],
    }


def has_account_role(user: Row, role: str) -> bool:
    return role in public_user(user)["roles"]


def require_account_role(role: str):
    def dependency(user: Row = Depends(get_current_user)) -> Row:
        if not has_account_role(user, role):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"The {role} role is required for this action.",
            )
        return user

    return dependency


def create_session_token(user: Row) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": str(user["id"]),
            "role": user["role"],
            "ver": user["token_version"],
            "iat": now,
            "exp": now + timedelta(minutes=SESSION_MINUTES),
        },
        get_signing_secret(),
        algorithm=JWT_ALGORITHM,
    )


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=SESSION_MINUTES * 60,
        httponly=True,
        secure=os.getenv("HOMEHUB_COOKIE_SECURE", "").lower() == "true",
        samesite="lax",
        path="/",
    )


def get_current_user(token: str | None = Cookie(default=None, alias=SESSION_COOKIE)) -> Row:
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Please log in.")
    try:
        claims = jwt.decode(token, get_signing_secret(), algorithms=[JWT_ALGORITHM])
        user_id = int(claims["sub"])
    except (jwt.InvalidTokenError, KeyError, TypeError, ValueError) as error:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Session expired. Please log in again.") from error
    with get_connection() as connection:
        user = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not user or not user["is_active"] or claims.get("ver") != user["token_version"]:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="This account session is no longer active.")
    return user


def require_admin(user: Row = Depends(get_current_user)) -> Row:
    if user["role"] != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Administrator access is required.")
    return user


def serialize_property(row: Row) -> dict[str, Any]:
    property_data = dict(row)
    property_data["price_negotiable"] = bool(property_data["price_negotiable"])
    property_data["messaging_enabled"] = bool(property_data.get("user_id"))
    property_data["photos"] = json.loads(property_data.pop("photos_json"))
    for private_field in ("owner_name", "phone", "whatsapp_number", "email"):
        property_data.pop(private_field, None)
    property_data.pop("user_id", None)
    return property_data


def serialize_admin_property(row: Row) -> dict[str, Any]:
    property_data = dict(row)
    property_data["price_negotiable"] = bool(property_data["price_negotiable"])
    property_data["photos"] = json.loads(property_data.pop("photos_json"))
    return property_data


def chat_image_payload(image_data: str) -> tuple[bytes, str, str]:
    match = re.fullmatch(
        r"data:image/(jpeg|png|webp|gif);base64,([A-Za-z0-9+/]*={0,2})",
        image_data,
    )
    if not match:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Choose a PNG, JPEG, WebP, or GIF image.",
        )
    try:
        image_bytes = base64.b64decode(match.group(2), validate=True)
    except binascii.Error as error:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The image data is invalid.") from error
    if not image_bytes or len(image_bytes) > CHAT_IMAGE_MAX_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Chat images must be no larger than 5 MB.",
        )
    mime_type = f"image/{match.group(1)}"
    signatures = {
        "image/jpeg": image_bytes.startswith(b"\xff\xd8\xff"),
        "image/png": image_bytes.startswith(b"\x89PNG\r\n\x1a\n"),
        "image/webp": len(image_bytes) >= 12 and image_bytes.startswith(b"RIFF") and image_bytes[8:12] == b"WEBP",
        "image/gif": image_bytes.startswith((b"GIF87a", b"GIF89a")),
    }
    if not signatures[mime_type]:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The image contents do not match its format.")
    extension = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}[mime_type]
    return image_bytes, mime_type, extension


def conversation_for_user(connection, conversation_id: int, user_id: int) -> Row:
    conversation = connection.execute(
        """
        SELECT id, buyer_user_id, owner_user_id, property_id
        FROM conversations
        WHERE id = ? AND (buyer_user_id = ? OR owner_user_id = ?)
        """,
        (conversation_id, user_id, user_id),
    ).fetchone()
    if not conversation:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    return conversation


def serialize_chat_message(row: Row, user_id: int) -> dict[str, Any]:
    if row["sender_user_id"] == user_id:
        delivery_status = "seen" if row["read_at"] else "delivered" if row["delivered_at"] else "sent"
    else:
        delivery_status = None
    return {
        "id": row["id"],
        "sender_user_id": row["sender_user_id"],
        "receiver_user_id": row["receiver_user_id"],
        "sender_name": row["sender_name"],
        "body": row["body"],
        "message_type": row["message_type"],
        "reply_to_message_id": row["reply_to_message_id"],
        "reply_to": {
            "id": row["reply_to_message_id"],
            "sender_name": row["reply_sender_name"],
            "body": row["reply_body"],
            "has_image": bool(row["reply_image_file"]),
        } if row["reply_to_message_id"] else None,
        "created_at": row["created_at"],
        "delivered_at": row["delivered_at"],
        "read_at": row["read_at"],
        "status": delivery_status,
        "attachment_url": f"/chat/attachments/{row['id']}" if row["image_file"] else None,
    }


def authenticate(email: str, password: str, allowed_role: str) -> Row:
    with get_connection() as connection:
        user = connection.execute(
            "SELECT * FROM users WHERE email = ? COLLATE NOCASE", (email.strip().lower(),)
        ).fetchone()
    if not user or not password_hasher.verify(password, user["password_hash"]):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Email or password is incorrect.")
    if not user["is_active"]:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This account has been disabled.")
    if allowed_role == "admin" and user["role"] != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This account is not an administrator.")
    if allowed_role == "user" and user["role"] == "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Use the administrator login.")
    return user


@app.post("/auth/register", status_code=status.HTTP_201_CREATED)
def register_user(user_data: UserCreate, response: Response):
    get_signing_secret()
    roles = ["buyer", "seller", "renter"]
    active_role = "buyer"
    with get_connection() as connection:
        existing = connection.execute(
            "SELECT id FROM users WHERE email = ? COLLATE NOCASE",
            (user_data.email.strip().lower(),),
        ).fetchone()
        if existing:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="An account with this email already exists.")
        cursor = connection.execute(
            """
            INSERT INTO users (
                name, email, password_hash, account_type, roles_json, active_role, phone, whatsapp_number
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_data.name.strip(),
                user_data.email.strip().lower(),
                password_hasher.hash(user_data.password),
                "buyer",
                json.dumps(roles),
                active_role,
                user_data.phone,
                user_data.whatsapp_number,
            ),
        )
        user = connection.execute("SELECT * FROM users WHERE id = ?", (cursor.lastrowid,)).fetchone()
    set_session_cookie(response, create_session_token(user))
    return {"user": public_user(user)}


@app.post("/auth/login")
def user_login(credentials: LoginRequest, response: Response):
    user = authenticate(credentials.email, credentials.password, "user")
    set_session_cookie(response, create_session_token(user))
    return {"user": public_user(user)}


@app.post("/auth/admin/login")
def admin_login(credentials: LoginRequest, response: Response):
    user = authenticate(credentials.email, credentials.password, "admin")
    set_session_cookie(response, create_session_token(user))
    return {"user": public_user(user)}


@app.post("/auth/logout")
def logout(response: Response):
    response.delete_cookie(
        key=SESSION_COOKIE,
        path="/",
        httponly=True,
        secure=os.getenv("HOMEHUB_COOKIE_SECURE", "").lower() == "true",
        samesite="lax",
    )
    return {"message": "Logged out."}


@app.get("/auth/me")
def get_session_user(user: Row = Depends(get_current_user)):
    return {"user": public_user(user)}


@app.patch("/users/me")
def update_profile(profile: ProfileUpdate, user: Row = Depends(get_current_user)):
    with get_connection() as connection:
        duplicate = connection.execute(
            "SELECT id FROM users WHERE email = ? COLLATE NOCASE AND id != ?",
            (profile.email.strip().lower(), user["id"]),
        ).fetchone()
        if duplicate:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="That email is already used by another account.")
        if profile.rental_preferences is None:
            connection.execute(
                "UPDATE users SET name = ?, email = ?, phone = ?, whatsapp_number = ? WHERE id = ?",
                (profile.name.strip(), profile.email.strip().lower(), profile.phone, profile.whatsapp_number, user["id"]),
            )
        else:
            connection.execute(
                """
                UPDATE users
                SET name = ?, email = ?, phone = ?, whatsapp_number = ?, rental_preferences_json = ?
                WHERE id = ?
                """,
                (
                    profile.name.strip(), profile.email.strip().lower(), profile.phone,
                    profile.whatsapp_number, json.dumps(profile.rental_preferences), user["id"],
                ),
            )
        updated = connection.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    return {"user": public_user(updated)}


@app.patch("/users/me/active-role")
def update_active_role(selection: ActiveRoleUpdate, user: Row = Depends(get_current_user)):
    if not has_account_role(user, selection.active_role):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This role is not assigned to your account.")
    with get_connection() as connection:
        connection.execute(
            "UPDATE users SET active_role = ? WHERE id = ?",
            (selection.active_role, user["id"]),
        )
        updated = connection.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    return {"user": public_user(updated)}


@app.post("/users/me/password")
def update_password(passwords: PasswordUpdate, response: Response, user: Row = Depends(get_current_user)):
    if not password_hasher.verify(passwords.current_password, user["password_hash"]):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect.")
    with get_connection() as connection:
        connection.execute(
            "UPDATE users SET password_hash = ?, token_version = token_version + 1 WHERE id = ?",
            (password_hasher.hash(passwords.new_password), user["id"]),
        )
    response.delete_cookie(
        key=SESSION_COOKIE,
        path="/",
        httponly=True,
        secure=os.getenv("HOMEHUB_COOKIE_SECURE", "").lower() == "true",
        samesite="lax",
    )
    return {"message": "Password updated. Please sign in again."}


@app.get("/users/me/listings")
def get_my_listings(user: Row = Depends(require_account_role("seller"))):
    with get_connection() as connection:
        rows = connection.execute(
            "SELECT * FROM properties WHERE user_id = ? ORDER BY id DESC", (user["id"],)
        ).fetchall()
    return [serialize_admin_property(row) for row in rows]


@app.patch("/users/me/listings/{property_id}")
def update_my_listing(property_id: int, listing: ListingUpdate, user: Row = Depends(require_account_role("seller"))):
    with get_connection() as connection:
        cursor = connection.execute(
            """
            UPDATE properties SET title = ?, price = ?, description = ?
            WHERE id = ? AND user_id = ?
            """,
            (listing.title.strip(), listing.price, listing.description, property_id, user["id"]),
        )
        if not cursor.rowcount:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property listing not found.")
        row = connection.execute("SELECT * FROM properties WHERE id = ?", (property_id,)).fetchone()
    return serialize_admin_property(row)


@app.patch("/users/me/listings/{property_id}/status")
def set_my_listing_status(property_id: int, status_data: ListingStatusUpdate, user: Row = Depends(require_account_role("seller"))):
    with get_connection() as connection:
        cursor = connection.execute(
            "UPDATE properties SET status = ? WHERE id = ? AND user_id = ?",
            (status_data.status, property_id, user["id"]),
        )
        if not cursor.rowcount:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property listing not found.")
        row = connection.execute("SELECT * FROM properties WHERE id = ?", (property_id,)).fetchone()
    return serialize_admin_property(row)


@app.delete("/users/me/listings/{property_id}")
def delete_my_listing(property_id: int, user: Row = Depends(require_account_role("seller"))):
    with get_connection() as connection:
        active_conversation = connection.execute(
            "SELECT 1 FROM conversations WHERE property_id = ? AND owner_user_id = ? LIMIT 1",
            (property_id, user["id"]),
        ).fetchone()
        if active_conversation:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This listing has message history and cannot be deleted. Mark it sold or rented to preserve the conversations.",
            )
        cursor = connection.execute(
            "DELETE FROM properties WHERE id = ? AND user_id = ?", (property_id, user["id"])
        )
        if not cursor.rowcount:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property listing not found.")
    return {"message": "Listing deleted."}


@app.post("/properties/{property_id}/conversation")
def open_property_conversation(property_id: int, user: Row = Depends(get_current_user)):
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        property_row = connection.execute(
            "SELECT id, user_id, status FROM properties WHERE id = ?",
            (property_id,),
        ).fetchone()
        if not property_row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property not found.")
        if property_row["user_id"] == user["id"]:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You cannot message yourself about your own listing.")
        if property_row["user_id"] is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This listing is not linked to an owner account, so chat is unavailable.",
            )
        conversation = connection.execute(
            """
            SELECT id FROM conversations
            WHERE property_id = ? AND buyer_user_id = ? AND owner_user_id = ?
            """,
            (property_id, user["id"], property_row["user_id"]),
        ).fetchone()
        if conversation:
            return {"conversation_id": conversation["id"], "created": False}
        if property_row["status"] != "Live":
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This listing is no longer available for new enquiries.")
        inquiry_cursor = connection.execute(
            "INSERT INTO inquiries (user_id, property_id, message) VALUES (?, ?, '')",
            (user["id"], property_id),
        )
        conversation_cursor = connection.execute(
            """
            INSERT INTO conversations (inquiry_id, property_id, buyer_user_id, owner_user_id)
            VALUES (?, ?, ?, ?)
            """,
            (inquiry_cursor.lastrowid, property_id, user["id"], property_row["user_id"]),
        )
    return {"conversation_id": conversation_cursor.lastrowid, "created": True}


@app.post("/inquiries", status_code=status.HTTP_201_CREATED)
def create_inquiry(inquiry: InquiryCreate, user: Row = Depends(get_current_user)):
    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        property_row = connection.execute(
            "SELECT id, user_id FROM properties WHERE id = ? AND status = 'Live'",
            (inquiry.property_id,),
        ).fetchone()
        if not property_row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Live property not found.")
        if property_row["user_id"] == user["id"]:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You cannot inquire about your own listing.")
        if property_row["user_id"] is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This listing is not linked to an owner account, so chat is unavailable.",
            )
        conversation = connection.execute(
            """
            SELECT id, inquiry_id FROM conversations
            WHERE property_id = ? AND buyer_user_id = ? AND owner_user_id = ?
            """,
            (inquiry.property_id, user["id"], property_row["user_id"]),
        ).fetchone()
        message_body = inquiry.message.strip()
        if conversation:
            conversation_id = conversation["id"]
            inquiry_id = conversation["inquiry_id"]
            connection.execute(
                "UPDATE inquiries SET message = ? WHERE id = ? AND message = ''",
                (message_body, inquiry_id),
            )
        else:
            cursor = connection.execute(
                "INSERT INTO inquiries (user_id, property_id, message) VALUES (?, ?, ?)",
                (user["id"], inquiry.property_id, message_body),
            )
            inquiry_id = cursor.lastrowid
            conversation_cursor = connection.execute(
                """
                INSERT INTO conversations (inquiry_id, property_id, buyer_user_id, owner_user_id)
                VALUES (?, ?, ?, ?)
                """,
                (inquiry_id, inquiry.property_id, user["id"], property_row["user_id"]),
            )
            conversation_id = conversation_cursor.lastrowid
        connection.execute(
            """
            INSERT INTO messages (conversation_id, sender_user_id, receiver_user_id, body)
            VALUES (?, ?, ?, ?)
            """,
            (conversation_id, user["id"], property_row["user_id"], message_body),
        )
        connection.execute(
            "UPDATE conversations SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (conversation_id,),
        )
        row = connection.execute(
            "SELECT id, property_id, message, status, created_at FROM inquiries WHERE id = ?",
            (inquiry_id,),
        ).fetchone()
    return {**dict(row), "conversation_id": conversation_id}


@app.get("/users/me/conversations")
def get_my_conversations(user: Row = Depends(get_current_user)):
    with get_connection() as connection:
        connection.execute(
            """
            UPDATE messages
            SET delivered_at = COALESCE(delivered_at, CURRENT_TIMESTAMP)
            WHERE sender_user_id != ?
              AND conversation_id IN (
                  SELECT id FROM conversations WHERE buyer_user_id = ? OR owner_user_id = ?
              )
            """,
            (user["id"], user["id"], user["id"]),
        )
        rows = connection.execute(
            """
            SELECT c.id, c.property_id, c.updated_at,
                   p.title AS property_title, p.location AS property_location, p.photos_json,
                   other_user.name AS other_person_name,
                   latest.id AS last_message_id, latest.body AS last_message,
                   latest.created_at AS last_message_at, latest.image_file AS last_image_file,
                   latest.sender_user_id AS last_message_sender_user_id,
                   (SELECT COUNT(*) FROM messages unread
                    WHERE unread.conversation_id = c.id
                      AND unread.sender_user_id != ?
                      AND unread.read_at IS NULL) AS unread_count
            FROM conversations c
            JOIN properties p ON p.id = c.property_id
            JOIN users other_user ON other_user.id = CASE
                WHEN c.buyer_user_id = ? THEN c.owner_user_id ELSE c.buyer_user_id
            END
            LEFT JOIN messages latest ON latest.id = (
                SELECT m.id FROM messages m
                WHERE m.conversation_id = c.id ORDER BY m.id DESC LIMIT 1
            )
            WHERE c.buyer_user_id = ? OR c.owner_user_id = ?
            ORDER BY c.updated_at DESC, c.id DESC
            """,
            (user["id"], user["id"], user["id"], user["id"]),
        ).fetchall()
    conversations = []
    for row in rows:
        property_photos = json.loads(row["photos_json"] or "[]")
        conversations.append(
            {
                "id": row["id"],
                "property_id": row["property_id"],
                "property_title": row["property_title"],
                "property_location": row["property_location"],
                "property_image": property_photos[0] if property_photos else None,
                "other_person_name": row["other_person_name"],
                "last_message": row["last_message"] or ("[Image]" if row["last_image_file"] else ""),
                "last_message_at": row["last_message_at"],
                "last_message_id": row["last_message_id"],
                "last_message_sender_user_id": row["last_message_sender_user_id"],
                "last_message_is_image": bool(row["last_image_file"]),
                "unread_count": row["unread_count"],
            }
        )
    return conversations


@app.get("/conversations/{conversation_id}/messages")
def get_conversation_messages(conversation_id: int, user: Row = Depends(get_current_user)):
    with get_connection() as connection:
        conversation_for_user(connection, conversation_id, user["id"])
        connection.execute(
            """
            UPDATE messages
            SET delivered_at = COALESCE(delivered_at, CURRENT_TIMESTAMP),
                read_at = COALESCE(read_at, CURRENT_TIMESTAMP)
            WHERE conversation_id = ? AND sender_user_id != ?
            """,
            (conversation_id, user["id"]),
        )
        rows = connection.execute(
            """
            SELECT m.*, sender.name AS sender_name,
                   reply.sender_user_id AS reply_sender_user_id,
                   reply_sender.name AS reply_sender_name,
                   reply.body AS reply_body, reply.image_file AS reply_image_file
            FROM messages m
            JOIN users sender ON sender.id = m.sender_user_id
            LEFT JOIN messages reply ON reply.id = m.reply_to_message_id
            LEFT JOIN users reply_sender ON reply_sender.id = reply.sender_user_id
            WHERE m.conversation_id = ?
            ORDER BY m.id
            """,
            (conversation_id,),
        ).fetchall()
    return [serialize_chat_message(row, user["id"]) for row in rows]


@app.post("/conversations/{conversation_id}/messages", status_code=status.HTTP_201_CREATED)
def send_conversation_message(
    conversation_id: int,
    message: ChatMessageCreate,
    user: Row = Depends(get_current_user),
):
    body = message.body.strip()
    if not body and not message.image_data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Write a message or attach an image.")

    with get_connection() as connection:
        conversation = conversation_for_user(connection, conversation_id, user["id"])
        if message.reply_to_message_id:
            replied_message = connection.execute(
                "SELECT id FROM messages WHERE id = ? AND conversation_id = ?",
                (message.reply_to_message_id, conversation_id),
            ).fetchone()
            if not replied_message:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="You can only reply to a message in this conversation.",
                )
        receiver_user_id = (
            conversation["owner_user_id"]
            if conversation["buyer_user_id"] == user["id"]
            else conversation["buyer_user_id"]
        )

    image_bytes = None
    mime_type = None
    extension = None
    if message.image_data:
        image_bytes, mime_type, extension = chat_image_payload(message.image_data)

    image_file = f"{uuid4().hex}{extension}" if extension else None
    if image_file:
        try:
            CHAT_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            (CHAT_UPLOAD_DIR / image_file).write_bytes(image_bytes)
        except OSError as error:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="The chat image could not be saved.",
            ) from error

    try:
        with get_connection() as connection:
            conversation_for_user(connection, conversation_id, user["id"])
            cursor = connection.execute(
                """
                INSERT INTO messages (
                    conversation_id, sender_user_id, receiver_user_id, reply_to_message_id,
                    message_type, body, image_file, image_mime
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conversation_id, user["id"], receiver_user_id, message.reply_to_message_id,
                    "image" if image_file and not body else "mixed" if image_file else "text",
                    body, image_file, mime_type,
                ),
            )
            message_id = cursor.lastrowid
            connection.execute(
                "UPDATE conversations SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (conversation_id,),
            )
            connection.execute(
                """
                UPDATE inquiries SET message = ?
                WHERE id = (SELECT inquiry_id FROM conversations WHERE id = ?)
                  AND message = ''
                """,
                (body or "[Image]", conversation_id),
            )
            row = connection.execute(
                """
                SELECT m.*, sender.name AS sender_name,
                       reply.sender_user_id AS reply_sender_user_id,
                       reply_sender.name AS reply_sender_name,
                       reply.body AS reply_body, reply.image_file AS reply_image_file
                FROM messages m JOIN users sender ON sender.id = m.sender_user_id
                LEFT JOIN messages reply ON reply.id = m.reply_to_message_id
                LEFT JOIN users reply_sender ON reply_sender.id = reply.sender_user_id
                WHERE m.id = ?
                """,
                (message_id,),
            ).fetchone()
    except (sqlite3.Error, HTTPException):
        if image_file:
            (CHAT_UPLOAD_DIR / image_file).unlink(missing_ok=True)
        raise
    return serialize_chat_message(row, user["id"])


@app.get("/chat/attachments/{message_id}")
def get_chat_attachment(message_id: int, user: Row = Depends(get_current_user)):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT m.image_file, m.image_mime, c.buyer_user_id, c.owner_user_id
            FROM messages m JOIN conversations c ON c.id = m.conversation_id
            WHERE m.id = ? AND m.image_file IS NOT NULL
            """,
            (message_id,),
        ).fetchone()
    if not row or user["id"] not in (row["buyer_user_id"], row["owner_user_id"]):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found.")
    image_path = CHAT_UPLOAD_DIR / Path(row["image_file"]).name
    if not image_path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found.")
    return FileResponse(
        image_path,
        media_type=row["image_mime"],
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@app.get("/users/me/inquiries")
def get_my_inquiries(user: Row = Depends(get_current_user)):
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT i.id, i.property_id, i.message, i.status, i.created_at, p.title, p.location
            FROM inquiries i JOIN properties p ON p.id = i.property_id
            WHERE i.user_id = ? ORDER BY i.id DESC
            """,
            (user["id"],),
        ).fetchall()
    return [dict(row) for row in rows]


@app.get("/users/me/listing-inquiries")
def get_listing_inquiries(user: Row = Depends(require_account_role("seller"))):
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT i.id, i.property_id, i.message, i.status, i.created_at,
                   p.title AS property_title, p.location,
                   u.name AS buyer_name, u.email AS buyer_email
            FROM inquiries i
            JOIN properties p ON p.id = i.property_id
            JOIN users u ON u.id = i.user_id
            WHERE p.user_id = ?
            ORDER BY i.id DESC
            """,
            (user["id"],),
        ).fetchall()
    return [dict(row) for row in rows]


@app.patch("/users/me/listing-inquiries/{inquiry_id}")
def update_listing_inquiry(
    inquiry_id: int,
    update: InquiryStatusUpdate,
    user: Row = Depends(require_account_role("seller")),
):
    with get_connection() as connection:
        cursor = connection.execute(
            """
            UPDATE inquiries SET status = ?
            WHERE id = ? AND property_id IN (
                SELECT id FROM properties WHERE user_id = ?
            )
            """,
            (update.status, inquiry_id, user["id"]),
        )
        if not cursor.rowcount:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Enquiry not found.")
        row = connection.execute(
            "SELECT id, property_id, message, status, created_at FROM inquiries WHERE id = ?",
            (inquiry_id,),
        ).fetchone()
    return dict(row)


@app.get("/users/me/wishlist")
def get_my_wishlist(user: Row = Depends(get_current_user)):
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT p.* FROM user_wishlist w
            JOIN properties p ON p.id = w.property_id
            WHERE w.user_id = ? AND p.status = 'Live'
            ORDER BY w.created_at DESC, p.id DESC
            """,
            (user["id"],),
        ).fetchall()
    return [serialize_property(row) for row in rows]


@app.post("/users/me/wishlist")
def update_my_wishlist(item: WishlistUpdate, user: Row = Depends(get_current_user)):
    with get_connection() as connection:
        property_row = connection.execute(
            "SELECT * FROM properties WHERE id = ? AND status = 'Live'",
            (item.property_id,),
        ).fetchone()
        if not property_row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Live property not found.")
        if item.saved:
            connection.execute(
                "INSERT INTO user_wishlist (user_id, property_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                (user["id"], item.property_id),
            )
        else:
            connection.execute(
                "DELETE FROM user_wishlist WHERE user_id = ? AND property_id = ?",
                (user["id"], item.property_id),
            )
    return {"saved": item.saved, "property_id": item.property_id}


@app.get("/admin/overview")
def get_admin_overview(_: Row = Depends(require_admin)):
    with get_connection() as connection:
        counts = connection.execute(
            """
            SELECT
              SUM(CASE WHEN status = 'Live' THEN 1 ELSE 0 END) AS active_listings,
              SUM(CASE WHEN status = 'Under Review' THEN 1 ELSE 0 END) AS pending_listings,
              (SELECT COUNT(*) FROM users WHERE role != 'admin') AS registered_users,
              (SELECT COUNT(*) FROM inquiries) AS inquiries
            FROM properties
            """
        ).fetchone()
    return {key: counts[key] or 0 for key in ("active_listings", "pending_listings", "registered_users", "inquiries")}


@app.get("/admin/listings")
def get_admin_listings(_: Row = Depends(require_admin)):
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT p.*, u.name AS owner_account_name, u.email AS owner_account_email
            FROM properties p LEFT JOIN users u ON u.id = p.user_id
            ORDER BY CASE p.status WHEN 'Under Review' THEN 0 ELSE 1 END, p.id DESC
            """
        ).fetchall()
    return [serialize_admin_property(row) for row in rows]


@app.patch("/admin/listings/{property_id}/moderation")
def moderate_listing(property_id: int, moderation: ModerationUpdate, _: Row = Depends(require_admin)):
    with get_connection() as connection:
        cursor = connection.execute(
            "UPDATE properties SET status = ? WHERE id = ?",
            (moderation.status, property_id),
        )
        if not cursor.rowcount:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Property listing not found.")
        row = connection.execute("SELECT * FROM properties WHERE id = ?", (property_id,)).fetchone()
    return serialize_admin_property(row)


@app.get("/admin/users")
def get_admin_users(search: str = Query(default="", max_length=120), _: Row = Depends(require_admin)):
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT * FROM users
            WHERE name LIKE ? OR email LIKE ?
            ORDER BY id DESC LIMIT 200
            """,
            (f"%{search}%", f"%{search}%"),
        ).fetchall()
    return [public_user(row) for row in rows]


@app.patch("/admin/users/{user_id}")
def update_admin_user(user_id: int, update: UserAdminUpdate, actor: Row = Depends(require_admin)):
    with get_connection() as connection:
        target = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not target:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found.")
        if target["id"] == actor["id"] and (not update.is_active or update.role != "admin"):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You cannot disable or demote your own admin account.")
        if target["role"] == "admin" and (not update.is_active or update.role != "admin"):
            other_admin = connection.execute(
                "SELECT id FROM users WHERE role = 'admin' AND is_active = 1 AND id != ?",
                (target["id"],),
            ).fetchone()
            if not other_admin:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="At least one active administrator must remain.")
        connection.execute(
            """
            UPDATE users SET role = ?, is_active = ?, token_version = token_version + 1
            WHERE id = ?
            """,
            (update.role, int(update.is_active), user_id),
        )
        updated = connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return public_user(updated)


@app.get("/admin/districts")
def get_district_analytics(_: Row = Depends(require_admin)):
    districts = {
        "Thiruvananthapuram", "Kollam", "Pathanamthitta", "Alappuzha", "Kottayam", "Idukki",
        "Ernakulam", "Thrissur", "Palakkad", "Malappuram", "Kozhikode", "Wayanad", "Kannur", "Kasaragod",
    }
    with get_connection() as connection:
        rows = connection.execute(
            "SELECT location FROM properties WHERE status != 'Rejected'"
        ).fetchall()
    counts: dict[str, int] = {}
    for row in rows:
        location_parts = (row["location"] or "").rsplit(",", 1)
        district = location_parts[-1].strip() if len(location_parts) > 1 else "Unspecified"
        if district not in districts:
            district = "Other / outside Kerala"
        counts[district] = counts.get(district, 0) + 1
    return [{"district": district, "listings": count} for district, count in sorted(counts.items())]


@app.get("/admin/inquiries")
def get_admin_inquiries(_: Row = Depends(require_admin)):
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT i.id, i.message, i.status, i.created_at, p.title AS property_title,
                   u.name AS user_name, u.email AS user_email
            FROM inquiries i
            JOIN properties p ON p.id = i.property_id
            JOIN users u ON u.id = i.user_id
            ORDER BY i.id DESC LIMIT 500
            """
        ).fetchall()
    return [dict(row) for row in rows]


@app.get("/")
def read_root():
    return {"message": "Welcome to the HomeHub API"}


@app.get("/properties")
def get_properties():
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT p.*, owner.name AS owner_account_name
            FROM properties p
            LEFT JOIN users owner ON owner.id = p.user_id
            WHERE p.status = 'Live'
            ORDER BY p.id
            """
        ).fetchall()
        return [serialize_property(row) for row in rows]


@app.get("/properties/{property_id}")
def get_property(property_id: int):
    with get_connection() as connection:
        connection.execute(
            "UPDATE properties SET views = views + 1 WHERE id = ? AND status = 'Live'",
            (property_id,),
        )
        row = connection.execute(
            """
            SELECT p.*, owner.name AS owner_account_name
            FROM properties p
            LEFT JOIN users owner ON owner.id = p.user_id
            WHERE p.id = ? AND p.status = 'Live'
            """,
            (property_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Live property not found.")
    return serialize_property(row)


@app.post("/properties", status_code=status.HTTP_201_CREATED)
def add_property(property_data: PropertyCreate, user: Row = Depends(require_account_role("seller"))):
    with get_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO properties (
                title, property_type, location, price,
                bedrooms, bathrooms, description, offer_type, area_value, area_unit,
                area_sqft, balconies, floor_number, price_negotiable, furnishing,
                owner_name, phone, whatsapp_number, email, photos_json, user_id, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                property_data.title,
                property_data.property_type,
                property_data.location,
                property_data.price,
                property_data.bedrooms,
                property_data.bathrooms,
                property_data.description,
                property_data.offer_type,
                property_data.area_value,
                property_data.area_unit,
                property_data.area_sqft,
                property_data.balconies,
                property_data.floor_number,
                int(property_data.price_negotiable),
                property_data.furnishing,
                user["name"],
                user["phone"] or property_data.phone,
                property_data.whatsapp_number,
                user["email"],
                json.dumps(property_data.photos),
                user["id"],
                "Under Review",
            ),
        )
        row = connection.execute(
            "SELECT * FROM properties WHERE id = ?",
            (cursor.lastrowid,),
        ).fetchone()
        return serialize_property(row)
