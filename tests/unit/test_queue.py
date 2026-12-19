import pytest

from bookarr.config import WaitConfig
from bookarr.queue import RequestClass, RequestPacer

pytestmark = pytest.mark.unit


class FakeTime:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def clock(self):
        return self.now

    def sleeper(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def test_first_request_no_wait_and_same_class_spaced():
    ft = FakeTime()
    pacer = RequestPacer(WaitConfig(search_seconds=10, download_seconds=10), clock=ft.clock, sleeper=ft.sleeper)
    pacer.acquire(RequestClass.SEARCH)
    assert ft.sleeps == []
    pacer.acquire(RequestClass.SEARCH)
    assert ft.sleeps == [10.0]


def test_class_interval_measured_since_previous_request_of_any_class():
    ft = FakeTime()
    pacer = RequestPacer(WaitConfig(search_seconds=30, download_seconds=5), clock=ft.clock, sleeper=ft.sleeper)
    pacer.acquire(RequestClass.SEARCH)
    pacer.acquire(RequestClass.DOWNLOAD)
    assert ft.sleeps == [5.0]
    pacer.acquire(RequestClass.SEARCH)
    # Dispatch timeline: search@0, download@5, search@35, download@40.
    assert ft.sleeps == [5.0, 30.0]
    pacer.acquire(RequestClass.DOWNLOAD)
    assert ft.sleeps == [5.0, 30.0, 5.0]
