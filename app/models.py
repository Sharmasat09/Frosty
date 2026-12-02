# couple-backend/app/models.py
from datetime import date, datetime
from typing import Literal, Optional
from pydantic import BaseModel, Field

PartnerRole = Literal["Satvik", "Tishya"]
BucketCategory = Literal[
    "travel", "food", "adventure", "date_night", "milestone", "cozy", "other"
]
BucketPriority = Literal["low", "medium", "high", "dream"]
BucketStatus = Literal["idea", "planned", "in_progress", "completed"]
BucketVisibility = Literal["shared", "personal"]

# -------- EVENTS (Screen 1) --------

class BucketSubtask(BaseModel):
    title: str = Field(..., min_length=1, max_length=150)
    done: bool = False


class BucketItemCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=150)
    description: str = ""
    category: BucketCategory = "other"
    priority: BucketPriority = "medium"
    status: BucketStatus = "idea"
    location: str | None = None
    estimated_budget: float | None = Field(default=None, ge=0)
    currency: str = Field(default="INR", max_length=10)
    target_date: date | None = None
    tags: list[str] = Field(default_factory=list)
    subtasks: list[BucketSubtask] = Field(default_factory=list)
    added_by: PartnerRole
    visibility: BucketVisibility = "shared"


class BucketItemUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=150)
    description: str | None = None
    category: BucketCategory | None = None
    priority: BucketPriority | None = None
    status: BucketStatus | None = None
    location: str | None = None
    estimated_budget: float | None = Field(default=None, ge=0)
    currency: str | None = Field(default=None, max_length=10)
    target_date: date | None = None
    tags: list[str] | None = None
    subtasks: list[BucketSubtask] | None = None
    visibility: BucketVisibility | None = None
    completion_note: str | None = None
    rating: int | None = Field(default=None, ge=1, le=5)


class BucketItemComplete(BaseModel):
    completion_note: str | None = None
    rating: int | None = Field(default=None, ge=1, le=5)




# couple-backend/app/models.py (add BucketReorderRequest and update BucketItemOut)
class BucketReorderRequest(BaseModel):
    ordered_ids: list[str]


class BucketItemOut(BaseModel):
    id: str
    title: str
    description: str
    category: BucketCategory
    priority: BucketPriority
    status: BucketStatus
    location: str | None = None
    estimated_budget: float | None = None
    currency: str = "INR"
    target_date: date | None = None
    tags: list[str] = Field(default_factory=list)
    subtasks: list[BucketSubtask] = Field(default_factory=list)
    added_by: PartnerRole
    visibility: BucketVisibility
    order_index: int = 0
    completed_at: datetime | None = None
    completion_note: str | None = None
    rating: int | None = None
    created_at: datetime
    updated_at: datetime
  
class EventCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)
    description: str = ""
    date: date  # expects "YYYY-MM-DD"


class EventUpdate(BaseModel):
    title: Optional[str] | None = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] | None = None
    date: Optional[date] | None = None


class EventOut(BaseModel):
    id: str
    title: str
    description: str
    date: date
    days_left: int
    is_today: bool


# -------- AGREEMENTS (Screen 3) --------
class ClauseCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=150)
    description: str = ""
    proposed_by: PartnerRole


class ClauseApprove(BaseModel):
    approved_by: PartnerRole


class ClauseOut(BaseModel):
    id: str
    title: str
    description: str
    proposed_by: PartnerRole
    status: Literal["pending", "finalized"]
    created_at: datetime
    approved_by: Optional[PartnerRole] | None = None
    approved_at: Optional[datetime] | None = None