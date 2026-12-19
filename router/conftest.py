import pytest
@pytest.fixture
def fails():
    collected = []
    yield collected
    if collected:
        pytest.fail("FAIL (%d):\n  %s" % (len(collected), "\n  ".join(collected)),
                    pytrace=False)
@pytest.fixture
def notes():
    return []
