import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import HTTPException, Request, UploadFile, status
from fastapi_pagination import Page
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app import crud
from app.core.auth import authenticate_user, create_access_token, hash_password
from app.core.config import settings
from app.core.payloads import BkCopyUpdateData, UserCreateData, UserCredentials
from app.models import (
    Audit,
    AuditOutcome,
    BkCopySchedule,
    BkCopyStatus,
    Book,
    BookCopy,
    Loan,
    LoanStatus,
    ScheduleStatus,
    TargetType,
    User,
)
from app.utils import (
    IMAGE_EXT_BY_MIME,
    IMAGE_MIME_BY_EXT,
    IMAGE_SNIFF_LEN,
    PROFILE_PIC_DIR,
    PROFILE_PIC_URL,
    FileTooLargeError,
    generate_book_copy_barcode,
    generate_staff_id,
    remove_file,
    safe_datetime_compare,
    save_file,
    sniff_image_mime,
)

logger = logging.getLogger(__name__)

loan_eligibility_exception = HTTPException(
    status.HTTP_403_FORBIDDEN, detail="User is not eligble for anymore loans"
)

schd_eligibility_exception = HTTPException(
    status.HTTP_403_FORBIDDEN, detail="User is not eligble for anymore schedules"
)

book_not_found_exception = HTTPException(
    status.HTTP_404_NOT_FOUND, detail="Book not found"
)

user_not_found_exception = HTTPException(
    status.HTTP_404_NOT_FOUND, detail="User not found"
)

internal_error_exception = HTTPException(
    status.HTTP_500_INTERNAL_SERVER_ERROR, detail="An internal error occured"
)

profile_pic_invalid_exception = HTTPException(
    status.HTTP_422_UNPROCESSABLE_CONTENT,
    detail="Only PNG, JPEG or WebP images are allowed",
)

profile_pic_too_large_exception = HTTPException(
    status.HTTP_413_CONTENT_TOO_LARGE,
    detail="Profile picture must be 2 MB or smaller",
)

book_integrity_exception = HTTPException(
    status.HTTP_409_CONFLICT, detail="Book with this title or ISBN already exists"
)

user_integrity_exception = HTTPException(
    status.HTTP_409_CONFLICT, detail="User with this email already exists"
)

book_copy_integrity_exception = HTTPException(
    status.HTTP_409_CONFLICT, detail="Error creating book copies"
)


async def create_audit_helper(db: AsyncSession, audit: Audit) -> None:
    try:
        await crud.add_audit_entry(db, audit)
    except SQLAlchemyError as e:
        logger.error(f"DataBase error adding audit entry: {e}")
        await db.rollback()
        # raise internal_error_exception
    else:
        await db.commit()


async def create_new_book_service(
    db: AsyncSession,
    book_data: Mapping[str, object],
    staff_user: User,
) -> None:
    book = Book(**book_data)
    audit = Audit(
        actor_id=staff_user.user_uid,
        outcome=AuditOutcome.SUCCESS,
        target_type=TargetType.BOOK,
        target_id=book.isbn,
    )

    try:
        await crud.create_new_book(db, book)
        logger.info(f"New book created: {book_data['title']}")
    except IntegrityError as e:
        logger.warning(f"Integrity error creating book: {e}")
        await db.rollback()
        audit.outcome = AuditOutcome.REJECTED
        await create_audit_helper(db, audit)
        raise book_integrity_exception
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        logger.error(f"DataBase error creating new book: {e}")
        await db.rollback()
        audit.outcome = AuditOutcome.FAILED
        await create_audit_helper(db, audit)
        raise internal_error_exception
    else:
        audit.outcome = AuditOutcome.SUCCESS
        await create_audit_helper(db, audit)
        await db.commit()


async def get_book_by_isbn_service(db: AsyncSession, isbn: str) -> Book:
    try:
        book = await crud.get_book_by_isbn(db, isbn)
        if not book or not book.is_active:
            raise book_not_found_exception

        logger.info(f"Retrieved book: {book.library_barcode}")
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        logger.error(f"DataBase error retrieving book: {e}")
        await db.rollback()
        raise internal_error_exception
    else:
        return book


async def soft_delete_book_by_isbn_service(
    request: Request, db: AsyncSession, isbn: str, admin_user: User
) -> Book:
    audit = Audit(
        actor_id=admin_user.user_uid,
        outcome=AuditOutcome.SUCCESS,
        target_type=TargetType.BOOK,
        target_id=isbn,
    )
    try:
        book = await crud.get_book_by_isbn(db, isbn)
        if not book:
            raise book_not_found_exception
        book_copies = await crud.get_bk_copies_by_isbn(db, isbn)
        if any(
            copy.status in (BkCopyStatus.BORROWED, BkCopyStatus.RESERVED)
            for copy in book_copies
        ):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail="Book has copies that are currently borrowed or reserved",
            )
        await crud.update_book(db, book, {"is_active": False})
        logger.info(f"Book-{book.library_barcode} status `deactivated`")
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        logger.error(f"DataBase error deactivating book: {e}")
        await db.rollback()
        audit.outcome = AuditOutcome.FAILED
        await create_audit_helper(db, audit)
        raise internal_error_exception
    else:
        audit.outcome = AuditOutcome.SUCCESS
        await create_audit_helper(db, audit)
        await db.commit()
        request.state.msg = {"message": f"Book-{book.library_barcode} deactivated"}
        return book


async def update_book_service(
    request: Request,
    db: AsyncSession,
    update_data: Mapping[str, object],
    isbn: str,
    current_user: User,
) -> User:
    audit = Audit(
        actor_id=current_user.user_uid,
        outcome=AuditOutcome.SUCCESS,
        target_type=TargetType.BOOK,
        target_id=isbn,
        details={"fields_updated": list(update_data.keys())},
    )
    try:
        book = await crud.get_book_by_isbn(db, isbn)
        if not book:
            raise book_not_found_exception
        await crud.update_book(db, book, update_data)
        logger.info(f"Book-{book.library_barcode} updated")
    except IntegrityError as e:
        await db.rollback()
        logger.warning(f"Integrity error updating book: {e}")
        audit.outcome = AuditOutcome.REJECTED
        await create_audit_helper(db, audit)
        raise book_integrity_exception
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        logger.error(f"DataBase error updating book: {e}")
        await db.rollback()
        audit.outcome = AuditOutcome.FAILED
        await create_audit_helper(db, audit)
        raise internal_error_exception
    else:
        audit.outcome = AuditOutcome.SUCCESS
        await create_audit_helper(db, audit)
        await db.commit()
        request.state.msg = {
            "message": f"Book-{book.library_barcode} updated, fields updated: {list(update_data.keys())}"
        }
        return current_user


async def add_book_copies_service(
    request: Request,
    db: AsyncSession,
    quantity: int,
    isbn: str,
    staff_user: User,
) -> dict[str, str]:
    audit = Audit(
        actor_id=staff_user.user_uid,
        outcome=AuditOutcome.SUCCESS,
        target_type=TargetType.BOOK,
        target_id=isbn,
        details={"quantity": quantity},
    )
    try:
        book_copies: list[BookCopy] = []
        last_serial = 0
        book = await crud.get_book_by_isbn(db, isbn)
        if not book:
            raise book_not_found_exception
        book_lib_barcode = book.library_barcode
        # get last bookcopy where isbn == book.isbn
        last_book_copy = await crud.get_last_book_copy(db, book)
        if last_book_copy:
            last_serial = last_book_copy.serial
        for _ in range(quantity):
            bk_copy_serial = last_serial + 1
            barcode = generate_book_copy_barcode(book_lib_barcode, bk_copy_serial)
            book_copy = BookCopy(
                book_isbn=isbn, serial=bk_copy_serial, copy_barcode=barcode
            )
            book_copies.append(book_copy)
            last_serial += 1
        await crud.add_book_copies(db, book_copies)
        logger.info(f"Created {quantity} copies of {isbn}")
    except IntegrityError as e:
        await db.rollback()
        logger.warning(f"Integrity error creating book copies: {e}")
        audit.outcome = AuditOutcome.REJECTED
        await create_audit_helper(db, audit)
        raise book_integrity_exception
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        logger.error(f"DataBase error adding book copies: {e}")
        await db.rollback()
        audit.outcome = AuditOutcome.FAILED
        await create_audit_helper(db, audit)
        raise internal_error_exception
    else:
        audit.outcome = AuditOutcome.SUCCESS
        await create_audit_helper(db, audit)
        await db.commit()
        msg = {"message": f"{quantity} copies of ISBN-{isbn} were created successfully"}
        request.state.msg = msg
        return msg


async def loan_book_service(
    db: AsyncSession, isbn: str, user_uid: str, staff_user: User
) -> dict[str, object]:
    created_loan = None
    updated_bk_copy = None
    bk_schedule_is_available = False
    audit = Audit(
        actor_id=staff_user.user_uid,
        outcome=AuditOutcome.SUCCESS,
        target_type=TargetType.BOOK,
        target_id=isbn,
    )
    try:
        user = await crud.get_user_by_uid(db, user_uid)
        if not user:
            raise user_not_found_exception
        user_loans = await crud.get_user_active_loans(db, user.user_uid)
        # TODO: change hardcoded values
        if (len(user_loans) >= 3) or (user.fine_balance >= 10):  # been a bit easy here
            raise loan_eligibility_exception

        bk_schedule = await crud.get_active_schedule(
            db, isbn, user.user_uid
        )  # returns first record
        if bk_schedule:
            reserved_bk_copy = await crud.get_reserved_bk_copy_by_barcode(
                db, bk_schedule.bk_copy_barcode
            )
            if not reserved_bk_copy:
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND, detail="Scheduled book copy not found"
                )
            if reserved_bk_copy.status != BkCopyStatus.RESERVED:
                raise HTTPException(
                    status.HTTP_409_CONFLICT,
                    detail="Scheduled book copy is not available",
                )
            loan_data = {
                "user_uid": user.user_uid,
                "bk_copy_barcode": reserved_bk_copy.copy_barcode,
            }
            loan = Loan(**loan_data)
            created_loan = await crud.create_loan(db, loan)
            updated_bk_copy = await crud.update_bk_copy(
                db, reserved_bk_copy, {"status": BkCopyStatus.BORROWED}
            )
            await crud.update_bk_schedule(
                db, bk_schedule, {"status": ScheduleStatus.CONSUMED}
            )
            logger.info("Retrieved scheduled book copy")
            bk_schedule_is_available = True

        if not bk_schedule_is_available:
            book_copy = await crud.get_book_copy(db, isbn)
            if not book_copy:
                raise HTTPException(
                    status.HTTP_404_NOT_FOUND,
                    detail=f"There are no available copies of ISBN-{isbn} currently and user does not have any active schedules",
                )
            loan_data = {
                "user_uid": user.user_uid,
                "bk_copy_barcode": book_copy.copy_barcode,
            }

            loan = Loan(**loan_data)
            created_loan = await crud.create_loan(db, loan)
            updated_bk_copy = await crud.update_bk_copy(
                db, book_copy, {"status": BkCopyStatus.BORROWED}
            )

            logger.info("Retrieved book copy")
    except IntegrityError as e:
        logger.warning(f"Integrity error fetching book_copy: {e}")
        await db.rollback()
        audit.outcome = AuditOutcome.REJECTED
        await create_audit_helper(db, audit)
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="Loan with this id already exists"
        )
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        logger.error(f"DataBase error fetching book_copy: {e}")
        await db.rollback()
        audit.outcome = AuditOutcome.FAILED
        await create_audit_helper(db, audit)
        raise internal_error_exception
    else:
        assert created_loan is not None
        assert updated_bk_copy is not None
        audit = Audit(
            actor_id=staff_user.user_uid,
            outcome=AuditOutcome.SUCCESS,
            target_type=TargetType.LOAN,
            target_id=created_loan.loan_id,
            details={
                "user_uid": user_uid,
                "bk_copy_barcode": updated_bk_copy.copy_barcode,
                "book_isbn": isbn,
                "was_scheduled": bk_schedule_is_available,
            },
        )
        await create_audit_helper(db, audit)
        await db.commit()
        if bk_schedule_is_available:
            return {
                "loan": created_loan,
                "book_copy": updated_bk_copy,
                "was_scheduled": True,
            }
        return {
            "loan": created_loan,
            "book_copy": updated_bk_copy,
            "was_scheduled": False,
        }


async def create_user_service(
    request: Request,
    db: AsyncSession,
    user_data: UserCreateData,
) -> dict[str, str]:
    try:
        data: dict[str, object] = {
            **user_data,
            "password": hash_password(user_data["password"]),
        }
        user = await crud.create_new_user(db, User(**data))
        request.state.actor = user
        logger.info("Created new user successfully")

    except IntegrityError as e:
        logger.warning(f"Integrity error creating new user: {e}")
        await db.rollback()
        audit = Audit(
            actor_id="unauthenticated",
            outcome=AuditOutcome.REJECTED,
            target_type=TargetType.USER,
            target_id=user_data["email"],
            details={"attempted_email": user_data["email"]},
        )
        await create_audit_helper(db, audit)
        raise user_integrity_exception
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        logger.error(f"DataBase error creating user: {e}")
        await db.rollback()
        audit = Audit(
            actor_id="unauthenticated",
            outcome=AuditOutcome.FAILED,
            target_type=TargetType.USER,
            target_id=user_data["email"],
            details={"attempted_email": user_data["email"]},
        )
        await create_audit_helper(db, audit)
        raise internal_error_exception  # update exceptions
    else:
        audit = Audit(
            actor_id=user.user_uid,
            outcome=AuditOutcome.SUCCESS,
            target_type=TargetType.USER,
            target_id=user.user_uid,
        )
        await create_audit_helper(db, audit)
        await db.commit()
        return {"message": "User created successfully", "user_uid": user.user_uid}


async def login_user_service(
    request: Request,
    db: AsyncSession,
    user_data: UserCredentials,
) -> dict[str, str]:
    try:
        ACCESS_TOKEN_EXPIRE_MINUTES = timedelta(
            minutes=settings.access_token_expire_minutes
        )
        user = await authenticate_user(request, user_data, db)
        token = create_access_token(user, ACCESS_TOKEN_EXPIRE_MINUTES)
    except HTTPException:
        await db.rollback()
        audit = Audit(
            actor_id="unauthenticated",
            outcome=AuditOutcome.REJECTED,
            target_type=TargetType.USER,
            target_id=user_data["email"],
            details={"attempted_email": user_data["email"]},
        )
        await create_audit_helper(db, audit)
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"DataBase error reading user: {e}")
        audit = Audit(
            actor_id="unauthenticated",
            outcome=AuditOutcome.FAILED,
            target_type=TargetType.USER,
            target_id=user_data["email"],
            details={"attempted_email": user_data["email"]},
        )
        await create_audit_helper(db, audit)
        raise internal_error_exception
    else:
        audit = Audit(
            actor_id=user.user_uid,
            outcome=AuditOutcome.SUCCESS,
            target_type=TargetType.USER,
            target_id=user.user_uid,
        )
        await create_audit_helper(db, audit)
        await db.commit()
        return {"access_token": token, "token_type": "bearer"}


async def get_all_non_staff_users_service(
    db: AsyncSession,
    role: str | None = None,
) -> Page[User]:
    try:
        users = await crud.get_all_non_staff_users(db, role)
        return users
    except HTTPException:
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()  # is rollback even necessary here?
        logger.error(f"DataBase error fetching users: {e}")
        raise internal_error_exception


async def get_all_books_service(
    db: AsyncSession,
    title: str | None = None,
    author: str | None = None,
    isbn: str | None = None,
) -> Page[Book]:
    try:
        books = await crud.get_all_active_books(db, title, author, isbn)
        return books
    except HTTPException:
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"DataBase error fetching books: {e}")
        raise internal_error_exception


async def get_user_schedules_service(
    db: AsyncSession,
    user_uid: str,
) -> list[dict[str, object]]:
    try:
        rows = await crud.get_user_schedules(db, user_uid)
        return [
            {
                "user_uid": schedule.user_uid,
                "bk_copy_barcode": schedule.bk_copy_barcode,
                "schedule_id": schedule.schedule_id,
                "status": schedule.status,
                "created_at": schedule.created_at,
                "book_isbn": book.isbn,
                "book_title": book.title,
                "book_author": book.author,
            }
            for schedule, book in (row.t for row in rows)
        ]
    except HTTPException:
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"DataBase error fetching schedules: {e}")
        raise internal_error_exception


async def get_all_active_loans_service(
    db: AsyncSession,
) -> Page[dict[str, object]]:
    try:
        page = await crud.get_all_active_loans(db)
        return page
    except HTTPException:
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"DataBase error fetching active loans: {e}")
        raise internal_error_exception


async def get_user_loans_service(
    db: AsyncSession,
    user_uid: str,
) -> Page[dict[str, object]]:
    try:
        page = await crud.get_user_loans(db, user_uid)
        return page
    except HTTPException:
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"DataBase error fetching user loans: {e}")
        raise internal_error_exception


async def return_book_loan_service(
    db: AsyncSession,
    bk_copy_barcode_: str,
    loan_id: str,
    staff_user: User,
) -> dict[str, str]:
    audit = Audit(
        actor_id=staff_user.user_uid,
        outcome=AuditOutcome.SUCCESS,
        target_type=TargetType.LOAN,
        target_id=loan_id,
    )
    try:
        fined: bool = False
        fine_fee: int = 0
        days_deltas: int = 0
        loan = await crud.get_loan_by_loan_id(db, loan_id)
        if not loan:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Loan not found")

        # I'll fix this later
        if bk_copy_barcode_ != loan.bk_copy_barcode:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Book-copy-barcode not the same as stated by loan",
            )

        book_returned = await crud.get_book_copy_by_barcode(db, bk_copy_barcode_)
        if not book_returned:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Book copy not found")
        if book_returned.status != BkCopyStatus.BORROWED:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                detail="This book copy is not currently on loan",
            )
        _ = await crud.update_bk_copy(
            db, book_returned, {"status": BkCopyStatus.IN_CHECK}
        )

        returned_at = datetime.now(UTC)
        loan_status = LoanStatus.RETURNED
        if safe_datetime_compare(returned_at, loan.due_at):  # overdue
            loan_status = LoanStatus.RETURNED_LATE
            days_deltas = (returned_at.date() - loan.due_at.date()).days
            fine = settings.late_fee_per_day * days_deltas
            fine_fee = fine
            user = await crud.get_user_by_uid(db, loan.user_uid)
            if not user:
                raise user_not_found_exception
            # Staff/admin borrowers are never fined; members accrue as before.
            if not user.is_staff:
                fined = True
                updated_fine = fine + user.fine_balance
                await crud.update_user(
                    db, user, update_data={"fine_balance": updated_fine}
                )

        loan_data = {"status": loan_status, "returned_at": returned_at}
        _ = await crud.update_loan(db, loan, loan_data)
    except HTTPException:
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"DataBase error clearing loan: {e}")
        audit.outcome = AuditOutcome.FAILED
        await create_audit_helper(db, audit)
        raise internal_error_exception
    else:
        details: dict[str, object] = {
            "loan_status": loan_status.value,
            "bk_copy_barcode": bk_copy_barcode_,
        }
        if fined:
            details.update({"days_delayed": days_deltas, "fine": fine_fee})
        audit = Audit(
            actor_id=staff_user.user_uid,
            outcome=AuditOutcome.SUCCESS,
            target_type=TargetType.LOAN,
            target_id=loan_id,
            details=details,
        )
        await create_audit_helper(db, audit)
        await db.commit()
        return (
            {
                "message": "User loan cleared, you have also been fined for delay",
                "delay time": f"{days_deltas} days",
                "fine": f"{fine_fee}",
            }
            if fined
            else {"message": "User loan cleared, awaiting staff inspection"}
        )


async def schedule_book_copy_service(
    db: AsyncSession, isbn: str, current_user: User
) -> dict[str, object]:
    audit = Audit(
        actor_id=current_user.user_uid,
        outcome=AuditOutcome.SUCCESS,
        target_type=TargetType.BOOK,
        target_id=isbn,
    )
    try:
        user_loans = await crud.get_user_active_loans(db, current_user.user_uid)
        if (len(user_loans) >= 3) or (current_user.fine_balance >= 10):
            raise schd_eligibility_exception

        book = await crud.get_book_by_isbn(db, isbn)
        if not book or not book.is_active:
            raise book_not_found_exception

        book_copy = await crud.get_book_copy(db, isbn)
        if not book_copy:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "NO_COPIES_AVAILABLE",
                    "message": "No available copies",
                },
            )

        _ = await crud.update_bk_copy(
            db, book_copy, update_data={"status": BkCopyStatus.RESERVED}
        )
        schedule_data = {
            "user_uid": current_user.user_uid,
            "bk_copy_barcode": book_copy.copy_barcode,
        }
        schedule = await crud.create_schedule(db, BkCopySchedule(**schedule_data))
    except IntegrityError as e:
        await db.rollback()
        logger.warning(f"Integrity error creating schedule: {e}")
        audit.outcome = AuditOutcome.REJECTED
        await create_audit_helper(db, audit)
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="Integrity error creating schedule"
        )
    except HTTPException:
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"DataBase error creating book copy schedule: {e}")
        audit.outcome = AuditOutcome.FAILED
        await create_audit_helper(db, audit)
        raise internal_error_exception
    else:
        audit = Audit(
            actor_id=current_user.user_uid,
            outcome=AuditOutcome.SUCCESS,
            target_type=TargetType.SCHEDULE,
            target_id=schedule.schedule_id,
            details={
                "book_isbn": book.isbn,
                "bk_copy_barcode": book_copy.copy_barcode,
            },
        )
        await create_audit_helper(db, audit)
        await db.commit()
        return {
            "message": "Schedule has been successfuly created",
            "note": "All schedules that have'nt been consumed will be cleared by 6pm",
            "schedule_info": {
                "user_uid": schedule.user_uid,
                "bk_copy_barcode": schedule.bk_copy_barcode,
                "schedule_id": schedule.schedule_id,
                "status": schedule.status,
                "created_at": schedule.created_at,
                "book_isbn": book.isbn,
                "book_title": book.title,
                "book_author": book.author,
            },
        }


async def create_audit_service(db: AsyncSession, details: Mapping[str, object]):
    try:
        audit = Audit(**details)
        await crud.add_audit(db, audit)
    except HTTPException:
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"DataBase error creating audit: {e}")
        raise internal_error_exception
    else:
        await db.commit()


async def create_staff_user_service(
    request: Request,
    db: AsyncSession,
    user_data: UserCreateData,
    admin_user: User,
) -> dict[str, str]:
    staff_id = generate_staff_id()
    audit = Audit(
        actor_id=admin_user.user_uid,
        outcome=AuditOutcome.SUCCESS,
        target_type=TargetType.USER,
        target_id=staff_id,
    )
    try:
        data: dict[str, object] = {
            **user_data,
            "password": hash_password(user_data["password"]),
            "user_uid": staff_id,
            "is_staff": True,
        }
        user = await crud.create_new_user(db, User(**data))
        logger.info("Created new staff user successfully")

    except IntegrityError as e:
        logger.warning(f"Integrity error creating new staff user: {e}")
        await db.rollback()
        audit.outcome = AuditOutcome.REJECTED
        await create_audit_helper(db, audit)
        raise user_integrity_exception
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        logger.error(f"DataBase error creating staff user: {e}")
        await db.rollback()
        audit.outcome = AuditOutcome.FAILED
        await create_audit_helper(db, audit)
        raise internal_error_exception  # update exceptions
    else:
        audit.outcome = AuditOutcome.SUCCESS
        await create_audit_helper(db, audit)
        await db.commit()
        msg = {"message": "Staff user created successfully", "user_uid": user.user_uid}
        request.state.msg = msg
        return msg


async def get_bk_copies_service(
    db: AsyncSession,
    status: BkCopyStatus | None = None,
    isbn: str | None = None,
) -> Page[dict[str, object]]:
    try:
        page = await crud.get_bk_copies(db, status, isbn)
        return page
    except HTTPException:
        await db.rollback()
        raise
    except SQLAlchemyError as e:
        await db.rollback()
        logger.error(f"DataBase error fetching book copies: {e}")
        raise internal_error_exception


async def update_bk_copies_status(
    request: Request,
    db: AsyncSession,
    data: Sequence[BkCopyUpdateData],
    staff_user: User,
) -> dict[str, object]:
    barcodes = {item["copy_barcode"] for item in data}  # remove duplicates
    audit = Audit(
        actor_id=staff_user.user_uid,
        outcome=AuditOutcome.SUCCESS,
        target_type=TargetType.BOOK_COPY,
        target_id=",".join(sorted(barcodes)),
        details={
            "barcodes": sorted(barcodes),
            "statuses": {item["copy_barcode"]: item["status"] for item in data},
        },
    )
    try:
        book_copies = await crud.get_bk_copies_by_barcode(db, barcodes)
        if not book_copies:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                detail="No book copies found for the provided barcodes",
            )
        fetched_barcodes = {bk.copy_barcode for bk in book_copies}
        not_found = barcodes - fetched_barcodes

        filtered_data = [
            item for item in data if item["copy_barcode"] in fetched_barcodes
        ]
        bk_map = {bk.copy_barcode: bk for bk in book_copies}
        ordered_copies = [bk_map[item["copy_barcode"]] for item in filtered_data]
        book_copies = list(book_copies)

        await crud.update_bk_copies_status(db, ordered_copies, filtered_data)
    except HTTPException:
        raise
    except SQLAlchemyError as e:
        logger.error(f"DataBase error updating book_copies: {e}")
        await db.rollback()
        audit.outcome = AuditOutcome.FAILED
        await create_audit_helper(db, audit)
        raise internal_error_exception  # update exceptions
    else:
        audit.outcome = AuditOutcome.SUCCESS
        await create_audit_helper(db, audit)
        await db.commit()
        msg: dict[str, object] = {
            "message": f"Updated {len(book_copies)} book copies successfully",
            "not_found_barcodes": list(not_found),
            "num_not_found": len(not_found),
        }
        request.state.msg = msg
        return msg


def get_profile_pic_dir() -> Path:
    base = (Path(settings.base_upload_path) / PROFILE_PIC_DIR).resolve()
    base.mkdir(parents=True, exist_ok=True)
    return base


async def save_user_profile_service(
    user: User, uploaded_file: UploadFile, db: AsyncSession
):
    audit = Audit(
        actor_id=user.user_uid,
        outcome=AuditOutcome.SUCCESS,
        target_type=TargetType.USER,
        target_id=user.user_uid,
    )
    content_type = (uploaded_file.content_type or "").lower()
    if content_type not in IMAGE_EXT_BY_MIME:
        raise profile_pic_invalid_exception

    header = uploaded_file.file.read(IMAGE_SNIFF_LEN)
    _ = uploaded_file.file.seek(0)
    if sniff_image_mime(header) != content_type:
        raise profile_pic_invalid_exception

    filename = f"{user.user_uid}{IMAGE_EXT_BY_MIME[content_type]}"
    base = get_profile_pic_dir()
    dst_path = base / filename

    try:
        _ = save_file(uploaded_file, dst_path, settings.profile_pic_max_bytes)
        old_filename = user.profile_pic
        await crud.save_profile_pic(db, user, filename)
    except FileTooLargeError:
        remove_file(dst_path)
        raise profile_pic_too_large_exception
    except HTTPException:
        remove_file(dst_path)
        raise
    except SQLAlchemyError as e:
        logger.error(f"DataBase error saving profile-pic path: {e}")
        remove_file(dst_path)
        await db.rollback()
        audit.outcome = AuditOutcome.FAILED
        await create_audit_helper(db, audit)
        raise internal_error_exception  # update exceptions
    else:
        audit.outcome = AuditOutcome.SUCCESS
        await create_audit_helper(db, audit)
        await db.commit()
        if old_filename and old_filename != filename:
            remove_file(base / old_filename, base_dir=base)
        return {"profile_picture_url": PROFILE_PIC_URL}


async def get_user_profile_service(user: User) -> tuple[Path, str]:
    if not user.profile_pic:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Profile pic not found")
    base = get_profile_pic_dir()
    file_path = (base / user.profile_pic).resolve()
    if not file_path.is_relative_to(base) or not file_path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Profile pic not found")
    media_type = IMAGE_MIME_BY_EXT.get(
        file_path.suffix.lower(), "application/octet-stream"
    )
    return file_path, media_type
