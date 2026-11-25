from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request

from app import services
from app.core.database import AsyncSession, get_session
from app.core.payloads import UserCredentials
from app.schemas.token import TokenResponse
from app.schemas.user import UserLogin

auth_router = APIRouter(prefix="/auth", tags=["auth"])


@auth_router.post("/login", response_model=TokenResponse, tags=["public"])
async def login_for_access_token(
    request: Request,
    form_data: Annotated[UserLogin, Form()],
    db: AsyncSession = Depends(get_session),
):
    credentials = UserCredentials(email=form_data.email, password=form_data.password)
    request.state.actor = {"email": credentials["email"]}  # safety net

    return await services.login_user_service(request, db, credentials)
