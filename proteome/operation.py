"""Кооперативная отмена; активация подготовленных данных синхронизирована."""
import contextvars
import threading
import time
from contextlib import contextmanager

CURRENT=contextvars.ContextVar('operation',default=None)


class Operation:
    def __init__(self,deadline):
        self.deadline=deadline
        self.cancelled=threading.Event()
        self.lock=threading.RLock()
    def check(self):
        if self.cancelled.is_set() or time.monotonic()>=self.deadline:
            raise TimeoutError('Operation cancelled')
    def cancel(self):
        with self.lock:self.cancelled.set()


def checkpoint(deadline=None):
    op=CURRENT.get()
    if op:op.check()
    if deadline and time.monotonic()>=deadline:raise TimeoutError('Deadline exceeded')


@contextmanager
def publication(deadline=None):
    op=CURRENT.get()
    lock=op.lock if op else threading.RLock()
    with lock:
        checkpoint(deadline)
        yield
