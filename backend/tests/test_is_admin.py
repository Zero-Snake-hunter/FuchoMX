"""El panel admin decide por el campo is_admin, que sale solo del rol guardado."""
from datetime import datetime

import pytest
from bson import ObjectId

from models import serialize_user


@pytest.mark.parametrize("extra,expected", [
    ({}, False), ({"role": "admin"}, True), ({"role": "Admin"}, False), ({"is_admin": True}, False),
])
def test_is_admin_sale_del_rol(extra, expected):
    user = {"_id": ObjectId(), "email": "a@example.com", "display_name": "A",
            "created_at": datetime(2026, 1, 1), **extra}
    assert serialize_user(user).is_admin is expected
