from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from fastapi_pagination import LimitOffsetPage

from app import services
from app.core.auth import (
    get_current_active_user,
    get_current_admin_user,
)
from app.core.database import AsyncSession, get_session
from app.core.payloads import UserCreateData
from app.models import User
from app.schemas.user import (
    ProfilePicResponse,
    UserCreate,
    UserProfileResponse,
    UserResponse,
)

users_router = APIRouter(prefix="/users", tags=["users"])


@users_router.get("/me", response_model=UserProfileResponse, tags=["user"])
async def get_my_profile(
    current_user: User = Depends(get_current_active_user),
):
    return current_user


#
# decide to keep it or not later
@users_router.get("", response_model=LimitOffsetPage[UserResponse], tags=["staff"])
async def get_all_non_staff_users(
    role: Annotated[Literal["staff"] | None, Query()] = None,
    _admin_user: User = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_session),
):
    return await services.get_all_non_staff_users_service(db, role)


@users_router.post("/create-staff-user", tags=["admin"])
async def create_new_staff_user(
    request: Request,
    form_data: Annotated[UserCreate, Form()],
    _admin_user: User = Depends(get_current_admin_user),
    db: AsyncSession = Depends(get_session),
):
    data = UserCreateData(
        full_name=form_data.full_name,
        email=form_data.email,
        password=form_data.password,
    )
    return await services.create_staff_user_service(request, db, data, _admin_user)


@users_router.post("/sign-up", status_code=status.HTTP_201_CREATED, tags=["public"])
async def create_new_user(
    request: Request,
    form_data: Annotated[UserCreate, Form()],
    db: AsyncSession = Depends(get_session),
):
    data = UserCreateData(
        full_name=form_data.full_name,
        email=form_data.email,
        password=form_data.password,
    )
    request.state.actor = {"email": data["email"]}  # safety net

    return await services.create_user_service(request, db, data)


@users_router.post(
    "/me/profile-picture",
    response_model=ProfilePicResponse,
    tags=["user"],
)
async def save_user_profile_pic(
    file: Annotated[UploadFile, File()],
    user: User = Depends(get_current_active_user),
    db: AsyncSession = Depends(get_session),
):
    return await services.save_user_profile_service(user, file, db)


@users_router.get("/me/profile-picture", tags=["user"])
async def get_user_profile_pic(
    user: User = Depends(get_current_active_user),
):
    file_path, media_type = await services.get_user_profile_service(user)

    return FileResponse(path=file_path, media_type=media_type)


# Note: You can inject request object in dependency signature
