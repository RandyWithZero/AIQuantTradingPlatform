"""One settings file per exclusively locked, serial personal desk (ADR 0007)."""

import os
import stat
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile

from backend.core.markets.samples import decode, encode

from .broker_binding import BrokerBinding, validate_record


def settings_path(db):
    path = db.resolve()
    return path.with_name(path.name + ".binding.json")


def read_record(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        # Only an absent record in an accessible workspace means unbound.
        path.parent.stat()
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 512:
            raise ValueError("INVALID_BINDING_RECORD")
        raw = os.read(fd, 513)
        if len(raw) != info.st_size:
            raise ValueError("INVALID_BINDING_RECORD")
        record = decode(raw)
        validate_record(record)
        return record
    finally:
        os.close(fd)


def _commit(path, record):
    if record is None:
        path.unlink()
    else:
        validate_record(record)
        with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(encode(record))
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class BindingSettings:
    """Storage uncertainty disables this instance, never the stock controls."""

    def __init__(self, path, config):
        self.path = path
        self._binding = None
        with suppress(OSError, ValueError):
            self._saved = read_record(path)
            self._binding = BrokerBinding(config, saved=self._saved, persist=self._persist)

    def _persist(self, record):
        try:
            if read_record(self.path) != self._saved:
                return False
            _commit(self.path, record)
            if read_record(self.path) != record:
                return False
        except (OSError, ValueError):
            return False
        self._saved = record
        return True

    def verified(self):
        if self._binding is not None:
            with suppress(OSError, ValueError):
                if read_record(self.path) == self._saved:
                    return self._binding
            self._binding = None
        raise ValueError("BINDING_UNCONFIRMED")
