from typing import TypedDict


class UserCredentials(TypedDict):
    email: str
    password: str


class UserCreateData(TypedDict):
    full_name: str
    email: str
    password: str


class BkCopyUpdateData(TypedDict):
    copy_barcode: str
    status: str
