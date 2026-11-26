import enum
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Enum, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.utils import (
    PROFILE_PIC_URL,
    default_loan_due_date,
    generate_barcode,
    generate_library_cardnumber,
    generate_loan_id,
    generate_schedule_id,
    generate_user_id,
)


class LoanStatus(enum.Enum):
    ACTIVE = "active"
    RETURNED = "returned"
    RETURNED_LATE = "returned_late"


class Event(enum.Enum):
    CHECKOUT = "checkout"
    CREATE_BOOK = "create_book"
    CREATE_BK_COPIES = "create_bk_copies"
    CREATE_USER = "create_user"
    FETCH_BOOK = "fetch_book"
    FETCH_USER = "fetch_user"
    LOGIN_ADMIN_USER = "login_admin_user"
    LOGIN_USER = "login_user"
    RETURN_BOOK = "return_book"
    SCHEDULE_BOOK = "schedule_book"
    UPDATE_BOOK = "update_book"
    UPDATE_BOOK_COPIES = "update_book_copies"
    UPDATE_PROFILE_PICTURE = "update_profile_picture"
    FETCH_BOOKS = "fetch_books"
    DELETE_BOOK = "delete_book"
    FETCH_USER_SCHEDULES = "fetch_user_schedules"
    FETCH_USER_PROFILE = "fetch_user_profile"
    FETCH_USER_LOANS = "fetch_user_loans"
    FETCH_ACTIVE_LOANS = "fetch_active_loans"
    CREATE_STAFF_USER = "create_staff_user"
    HEALTH = "health"
    ROOT = "root"
    UNIDENTIFIED_EVENT = "unidentified_event"  # safety net
    REJECTED_EVENT = "rejected_event"


class BkCopyStatus(enum.Enum):
    AVAILABLE = "AVAILABLE"
    LOST = "LOST"
    DAMAGED = "DAMAGED"
    BORROWED = "BORROWED"
    IN_CHECK = "IN_CHECK"
    RESERVED = "RESERVED"


class ScheduleStatus(enum.Enum):
    ACTIVE = "active"
    CONSUMED = "consumed"
    EXPIRED = "expired"


class Book(Base):
    __tablename__: str = "books"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    author: Mapped[str] = mapped_column(String(100), nullable=False)
    isbn: Mapped[str] = mapped_column(String(50), unique=True, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    library_barcode: Mapped[str] = mapped_column(
        String(50), unique=True, nullable=False, default=generate_barcode
    )
    available: Mapped[bool] = mapped_column(Boolean, default=True)
    location: Mapped[str] = mapped_column(String(50), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=True, onupdate=func.now()
    )

    copies: Mapped[list["BookCopy"]] = relationship("BookCopy", lazy="selectin")

    @property
    def available_copies(self) -> int:
        return sum(1 for copy in self.copies if copy.status == BkCopyStatus.AVAILABLE)


class User(Base):
    __tablename__: str = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_uid: Mapped[str] = mapped_column(
        String(50), unique=True, default=generate_user_id
    )
    full_name: Mapped[str] = mapped_column(String(50), nullable=False)
    email: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    password: Mapped[str] = mapped_column(String, nullable=False)
    card_number: Mapped[str] = mapped_column(
        String(50), unique=True, default=generate_library_cardnumber
    )
    profile_pic: Mapped[str] = mapped_column(String(100), nullable=True)
    fine_balance: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    is_staff: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    is_superuser: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=True, onupdate=func.now()
    )

    loans: Mapped[list["Loan"]] = relationship("Loan", back_populates="user")

    @property
    def profile_picture_url(self) -> str | None:
        if not self.profile_pic:
            return None
        return PROFILE_PIC_URL


class Loan(Base):
    __tablename__: str = "loans"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    loan_id: Mapped[str] = mapped_column(
        String(50), unique=True, default=generate_loan_id
    )
    user_uid: Mapped[str] = mapped_column(String, ForeignKey("users.user_uid"))
    bk_copy_barcode: Mapped[str] = mapped_column(
        String, ForeignKey("book_copies.copy_barcode"), index=True
    )
    status: Mapped[enum.Enum] = mapped_column(
        Enum(LoanStatus), default=LoanStatus.ACTIVE
    )
    checked_out_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    due_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=default_loan_due_date
    )
    returned_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=True, onupdate=func.now()
    )

    user: Mapped[list["User"]] = relationship("User", back_populates="loans")


class BookCopy(Base):
    __tablename__: str = "book_copies"

    copy_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    book_isbn: Mapped[str] = mapped_column(
        String(50), ForeignKey("books.isbn"), nullable=False, index=True
    )
    serial: Mapped[int] = mapped_column(Integer, nullable=False)
    copy_barcode: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    status: Mapped[enum.Enum] = mapped_column(
        Enum(BkCopyStatus), default=BkCopyStatus.AVAILABLE
    )

    schedule: Mapped[list["BkCopySchedule"]] = relationship(
        "BkCopySchedule", back_populates="bk_copy"
    )


class BkCopySchedule(Base):
    __tablename__: str = "bk_copy_schedules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_uid: Mapped[str] = mapped_column(
        String(50), ForeignKey("users.user_uid"), nullable=False
    )
    bk_copy_barcode: Mapped[str] = mapped_column(
        String(50), ForeignKey("book_copies.copy_barcode"), nullable=False
    )
    schedule_id: Mapped[str] = mapped_column(
        String(50), nullable=False, default=generate_schedule_id
    )
    status: Mapped[enum.Enum] = mapped_column(
        Enum(ScheduleStatus), default=ScheduleStatus.ACTIVE, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    bk_copy: Mapped[list["BookCopy"]] = relationship(
        "BookCopy", back_populates="schedule"
    )


class AuditOutcome(enum.Enum):
    SUCCESS = "success"
    FAILED = "failed"
    REJECTED = "rejected"


class TargetType(enum.Enum):
    USER = "user"
    BOOK = "book"
    BOOK_COPY = "book_copy"
    LOAN = "loan"
    SCHEDULE = "schedule"


class Audit(Base):
    __tablename__: str = "audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(50), nullable=False)
    outcome: Mapped[enum.Enum] = mapped_column(Enum(AuditOutcome), nullable=False)
    target_type: Mapped[enum.Enum] = mapped_column(Enum(TargetType), nullable=False)
    target_id: Mapped[str] = mapped_column(String(50), nullable=False)
    details: Mapped[JSON] = mapped_column(JSON, nullable=True)
    audited_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
