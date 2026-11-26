from typing import Annotated

from fastapi import APIRouter, Body, Depends, Form, Query, Request, status
from fastapi_pagination import LimitOffsetPage
from starlette.status import HTTP_204_NO_CONTENT

from app import services
from app.core.auth import (
    get_current_active_user,
    get_current_admin_user,
    get_current_staff_user,
)
from app.core.database import AsyncSession, get_session
from app.core.payloads import BkCopyUpdateData
from app.models import BkCopyStatus, User
from app.schemas.book import (
    ActiveLoanItem,
    BkCopyItem,
    BkCopyLoanResponse,
    BkCopyScheduleInfo,
    BkCopyUpdateResponse,
    BookCopyForm,
    BookCreate,
    BookResponse,
    BookUpdate,
    FullScheduleInfo,
    ListBkUpdate,
    LoanForm,
    LoanReturnForm,
    MyLoanItem,
)

books_router = APIRouter(prefix="/books", tags=["books"])


@books_router.get("", response_model=LimitOffsetPage[BookResponse], tags=["user"])
async def get_all_books(
    title: Annotated[str | None, Query()] = None,
    author: Annotated[str | None, Query()] = None,
    isbn: Annotated[str | None, Query()] = None,
    _current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_session),
):
    return await services.get_all_books_service(db, title, author, isbn)


@books_router.get("/fetch", response_model=BookResponse, tags=["user"])
async def get_book_by_ISBN(
    isbn: Annotated[str, Query()],
    _current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_session),
):
    book = await services.get_book_by_isbn_service(db, isbn)
    return book


@books_router.post("", status_code=status.HTTP_201_CREATED, tags=["staff"])
async def create_book(
    book_create: Annotated[BookCreate, Form()],
    _staff_user: User = Depends(get_current_staff_user),
    db: AsyncSession = Depends(get_session),
):
    book_data = book_create.model_dump()
    await services.create_new_book_service(db, book_data, _staff_user)
    return {"message": "Created new book successully"}


@books_router.put("/{isbn}", status_code=status.HTTP_204_NO_CONTENT, tags=["staff"])
async def update_book(
    request: Request,
    isbn: str,
    update_data: Annotated[BookUpdate, Form()],
    staff_user: User = Depends(get_current_staff_user),
    db: AsyncSession = Depends(get_session),
):
    book_update_data = update_data.model_dump(exclude_unset=True)
    _ = await services.update_book_service(
        request, db, book_update_data, isbn, staff_user
    )


@books_router.post(
    "/generate-copies", status_code=status.HTTP_201_CREATED, tags=["staff"]
)
async def add_book_copies(
    request: Request,
    add_copies_form: Annotated[BookCopyForm, Form()],
    _staff_user: User = Depends(get_current_staff_user),
    db: AsyncSession = Depends(get_session),
):
    return await services.add_book_copies_service(
        request=request,
        db=db,
        quantity=add_copies_form.quantity,
        isbn=add_copies_form.isbn,
        staff_user=_staff_user,
    )


@books_router.delete("/{isbn}", status_code=HTTP_204_NO_CONTENT, tags=["admin"])
async def delete_book(
    request: Request,
    isbn: str,
    _admin_user: User = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_session),
):
    _ = await services.soft_delete_book_by_isbn_service(request, db, isbn, _admin_user)


@books_router.post("/loan-return", tags=["staff"])
async def return_book_loan(
    return_loan_form: Annotated[LoanReturnForm, Form()],
    _staff_user: User = Depends(get_current_staff_user),
    db: AsyncSession = Depends(get_session),
):
    return await services.return_book_loan_service(
        db, return_loan_form.bk_copy_barcode, return_loan_form.loan_id, _staff_user
    )


@books_router.post(
    "/loan-book",
    response_model=BkCopyLoanResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["staff"],
)
async def loan_book(
    form_data: Annotated[LoanForm, Form()],
    _staff_user: User = Depends(get_current_staff_user),
    db: AsyncSession = Depends(get_session),
):
    return await services.loan_book_service(
        db, form_data.isbn, form_data.user_uid, _staff_user
    )


@books_router.post(
    "/schedule-book",
    response_model=FullScheduleInfo,
    status_code=status.HTTP_201_CREATED,
    tags=["user"],
)
async def schedule_book(
    isbn: Annotated[str, Query()],
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_session),
):
    schedule_info = await services.schedule_book_copy_service(db, isbn, current_user)
    return schedule_info


@books_router.get(
    "/bk-copies", response_model=LimitOffsetPage[BkCopyItem], tags=["staff"]
)
async def get_bk_copies(
    status: Annotated[BkCopyStatus | None, Query()] = None,
    isbn: Annotated[str | None, Query()] = None,
    _staff_user: User = Depends(get_current_staff_user),
    db: AsyncSession = Depends(get_session),
):
    return await services.get_bk_copies_service(db, status, isbn)


@books_router.patch("/bk-copies", response_model=BkCopyUpdateResponse, tags=["staff"])
async def update_bk_copies(
    request: Request,
    data: ListBkUpdate = Body(),
    _staff_user: User = Depends(get_current_staff_user),
    db: AsyncSession = Depends(get_session),
):
    book_copies = [
        BkCopyUpdateData(copy_barcode=copy.copy_barcode, status=copy.status)
        for copy in data.book_copies
    ]
    return await services.update_bk_copies_status(request, db, book_copies, _staff_user)


@books_router.get(
    "/schedules/me", response_model=list[BkCopyScheduleInfo], tags=["user"]
)
async def get_user_schedules(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_session),
):
    return await services.get_user_schedules_service(db, current_user.user_uid)


@books_router.get(
    "/loans/me", response_model=LimitOffsetPage[MyLoanItem], tags=["user"]
)
async def get_my_loans(
    current_user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_session),
):
    return await services.get_user_loans_service(db, current_user.user_uid)


@books_router.get(
    "/loans/active", response_model=LimitOffsetPage[ActiveLoanItem], tags=["staff"]
)
async def get_active_loans(
    _staff_user: User = Depends(get_current_staff_user),
    db: AsyncSession = Depends(get_session),
):
    return await services.get_all_active_loans_service(db)


# fastapi depends should return a single value, you can unpack
# after
