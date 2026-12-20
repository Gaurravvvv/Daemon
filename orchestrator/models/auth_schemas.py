from typing import Literal, Optional

from pydantic import BaseModel, EmailStr, Field, field_validator


def validate_password_strength(value: str) -> str:
    """Enforce password complexity (upper, lower, digit, symbol) and reject control chars."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("Password cannot contain control characters.")
    if not any(ch.isupper() for ch in value):
        raise ValueError("Password must include at least one uppercase letter.")
    if not any(ch.islower() for ch in value):
        raise ValueError("Password must include at least one lowercase letter.")
    if not any(ch.isdigit() for ch in value):
        raise ValueError("Password must include at least one number.")
    if not any((not ch.isalnum()) and (not ch.isspace()) for ch in value):
        raise ValueError("Password must include at least one symbol (e.g. !@#$%).")
    return value


class SignupRequest(BaseModel):
    first_name: str = Field(..., min_length=1, max_length=60)
    last_name: str = Field(..., min_length=1, max_length=60)
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    confirm_password: str = Field(..., min_length=8, max_length=128)
    default_role: Literal["orchestrator", "worker"] = "orchestrator"

    @field_validator("first_name", "last_name")
    @classmethod
    def _strip_name(cls, val: str) -> str:
        cleaned = val.strip()
        if not cleaned:
            raise ValueError("Name cannot be blank")
        return cleaned

    @field_validator("password")
    @classmethod
    def _validate_signup_password(cls, val: str) -> str:
        return validate_password_strength(val)


class VerifyOtpRequest(BaseModel):
    email: EmailStr
    otp: str = Field(..., min_length=6, max_length=6)


class ResendOtpRequest(BaseModel):
    email: EmailStr


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)


class GoogleExchangeRequest(BaseModel):
    code: str = Field(..., min_length=8)


class ProfileUpdateRequest(BaseModel):
    first_name: str = Field(..., min_length=1, max_length=60)
    last_name: str = Field(..., min_length=1, max_length=60)
    default_role: Literal["orchestrator", "worker"] = "orchestrator"
    default_pool_id: str = Field(default="public_pool", min_length=1, max_length=80)

    @field_validator("first_name", "last_name", "default_pool_id")
    @classmethod
    def _strip_required(cls, val: str) -> str:
        cleaned = val.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned


class ChangePasswordRequest(BaseModel):
    current_password: Optional[str] = None
    new_password: str = Field(..., min_length=8, max_length=128)
    confirm_password: str = Field(..., min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _validate_change_password(cls, val: str) -> str:
        return validate_password_strength(val)


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    email: EmailStr
    otp: str = Field(..., min_length=6, max_length=6)
    new_password: str = Field(..., min_length=8, max_length=128)
    confirm_password: str = Field(..., min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _validate_reset_password(cls, val: str) -> str:
        return validate_password_strength(val)
