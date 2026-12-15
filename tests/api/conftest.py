import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src" / "api"))

from app.seed import sid  # noqa: E402
from app.store import Store  # noqa: E402



@pytest.fixture
def store():
    # Новий Store на кожен тест; хешування паролів у seed займає частку секунди
    return Store()


@pytest.fixture
def olya(store):
    return store.users[sid("user", "olya")]


@pytest.fixture
def andrii(store):
    return store.users[sid("user", "andrii")]
