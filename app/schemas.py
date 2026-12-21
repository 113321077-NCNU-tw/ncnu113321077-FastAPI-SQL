"""Pydantic schemas：API 輸入格式與驗證（白名單驗證：型別、長度、格式、範圍）"""
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

URL_PATTERN = r"^https?://[^\s<>\"']{3,390}$"
HTTPS_PATTERN = r"^https://[^\s<>\"']{3,390}$"


class RegisterIn(BaseModel):
    account: str = Field(pattern=r"^[A-Za-z0-9_]{3,30}$", description="3~30 字英數或底線")
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    display_name: str = Field(min_length=1, max_length=30)
    password: str = Field(min_length=8, max_length=72, description="8~72 字元（bcrypt 上限 72 bytes）")


class LoginIn(BaseModel):
    account: str = Field(min_length=1, max_length=30)
    password: str = Field(min_length=1, max_length=72)


class SpecIn(BaseModel):
    key: str = Field(pattern=r"^[a-z0-9_]{1,40}$")
    value: str = Field(max_length=100)


class AuctionCreateIn(BaseModel):
    category_id: int = Field(ge=0)
    title: str = Field(min_length=2, max_length=100)
    description: str = Field(default="", max_length=2000)
    item_condition: Literal["New", "LikeNew", "Good", "Fair", "ForParts"]
    original_brand: str = Field(min_length=1, max_length=50)
    original_model: str = Field(min_length=1, max_length=100)
    original_url: str = Field(pattern=URL_PATTERN, description="原廠商品頁連結")
    start_price: int = Field(ge=1, le=10_000_000)
    reserve_price: int | None = Field(default=None, ge=1, le=10_000_000)
    bid_increment: int = Field(default=50, ge=1, le=100_000)
    duration_minutes: int = Field(ge=1, le=14 * 24 * 60)
    extend_window_sec: int = Field(default=120, ge=0, le=3600)
    extend_sec: int = Field(default=120, ge=0, le=3600)
    max_extend_count: int = Field(default=30, ge=0, le=100)
    specs: list[SpecIn] = Field(default_factory=list, max_length=30)
    images: list[Annotated[str, Field(pattern=HTTPS_PATTERN)]] = Field(default_factory=list, max_length=8)
    is_test: bool = False
    bidding_paused: bool | None = None


class BidIn(BaseModel):
    amount: int = Field(ge=1, le=100_000_000)


class CommentIn(BaseModel):
    content: str = Field(min_length=1, max_length=500)


class ReportIn(BaseModel):
    report_type: Literal["Abandon", "FakeItem", "InvalidImage", "Comment", "Other"]
    content: str = Field(min_length=1, max_length=1000)


class AbandonIn(BaseModel):
    reason: str = Field(min_length=1, max_length=200)


class DeviceIn(BaseModel):
    category_id: int = Field(ge=0)
    name: str = Field(min_length=1, max_length=50)
    specs: list[SpecIn] = Field(default_factory=list, max_length=30)


class CustomCompatibilityIn(BaseModel):
    device_category_id: int | None = Field(default=None, ge=0)
    free_text: str = Field(default="", max_length=1000)
    specs: list[SpecIn] = Field(default_factory=list, max_length=30)
    tolerance_pct: float = Field(default=0.0, ge=0.0, le=20.0)


class ReviewImageIn(BaseModel):
    approve: bool
    reason: str | None = Field(default=None, max_length=100)


class ResolveReportIn(BaseModel):
    status: Literal["Resolved", "Rejected"]
    resolution: str = Field(min_length=1, max_length=500)
    mark_abandoned: bool = False


class HideCommentIn(BaseModel):
    reason: str = Field(min_length=1, max_length=100)


class MemberUpdateIn(BaseModel):
    status: Literal["Active", "Suspended"] | None = None
    role_id: Literal[1, 2] | None = None

    @model_validator(mode="after")
    def require_at_least_one(self):
        if self.status is None and self.role_id is None:
            raise ValueError("status 或 role_id 至少須提供一項")
        return self


class AuctionPauseIn(BaseModel):
    bidding_paused: bool
    is_test: bool | None = None


class TestTimingIn(BaseModel):
    milliseconds_from_now: int = Field(ge=100, le=3_600_000)
