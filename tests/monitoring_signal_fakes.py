"""A fake ``lsof`` and a fake HTTP connection for the port signals."""

from __future__ import annotations

import dataclasses
import http.client
import re
import subprocess
from typing import Any

LSOF = "/usr/sbin/lsof"
CONFIG_PATH = "/api/v1/status/config"
REAL_RUN = subprocess.run
REAL_HTTP = http.client.HTTPConnection
TEXT_KEYS = ("text", "universal_newlines", "encoding", "errors")

type Answer = tuple[int, bytes] | BaseException


class LsofFake:
    """Model ``subprocess.run`` for ``lsof`` and pass other commands on."""

    def __init__(self) -> None:
        """Start with no ``lsof`` on the machine."""
        self.names: dict[int, list[str]] | None = None
        self.error: BaseException | None = None
        self.output: bytes | None = None
        self.code: int | None = None
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, *args: Any, **kw: Any) -> Any:
        """Answer an ``lsof`` command, or run a different command.

        Args:
            *args: The values of ``subprocess.run``.
            **kw: The named values of ``subprocess.run``.

        Returns:
            The result of the fake ``lsof`` or of the real command.

        Raises:
            BaseException: The error of the fake, if it has one.
        """
        argv = args[0] if args else kw.get("args", ())
        if isinstance(argv, str):
            words = argv.split()
        else:
            words = [str(word) for word in argv]
        if not words or "lsof" not in words[0]:
            return REAL_RUN(*args, **kw)
        self.calls.append((words, kw))
        if self.error is not None:
            raise self.error
        if self.names is None and self.output is None:
            raise FileNotFoundError(LSOF)
        return self._result(words, kw)

    def _result(
        self, words: list[str], kw: dict[str, Any]
    ) -> subprocess.CompletedProcess[Any]:
        """Build the result of one ``lsof`` call.

        Args:
            words: The command line.
            kw: The named values of the call.

        Returns:
            The result. With no ``code``, an empty output has the exit
            code 1.

        Raises:
            CalledProcessError: If the call has ``check`` and the exit
                code is not 0.
            UnicodeDecodeError: If a text call gets bytes that are not
                text, as the real call does.
        """
        data = self.output
        if data is None:
            port = self.port(words)
            names = (self.names or {}).get(port, [])
            lines = [
                f"p{100 + at}\nc{name}\nf9\nn127.0.0.1:{port}\n"
                for at, name in enumerate(names)
            ]
            data = "".join(lines).encode()
        code = self.code
        if code is None:
            code = 0 if data else 1
        out: str | bytes = data
        err: str | bytes = b""
        if any(kw.get(key) for key in TEXT_KEYS):
            encoding = kw.get("encoding") or "utf-8"
            errors = kw.get("errors") or "strict"
            out, err = data.decode(encoding, errors), ""
        if code and kw.get("check"):
            raise subprocess.CalledProcessError(code, words, out, err)
        return subprocess.CompletedProcess(words, code, out, err)

    @staticmethod
    def port(words: list[str]) -> int:
        """Return the port of an ``lsof`` command line, or 0.

        Args:
            words: The command line.

        Returns:
            The port of the word ``-iTCP:<port>``.
        """
        for word in words:
            found = re.fullmatch(r"-iTCP:(\d+)", word)
            if found:
                return int(found[1])
        return 0

    def ports(self) -> set[int]:
        """Return the ports of all ``lsof`` calls."""
        return {self.port(words) for words, _ in self.calls}


@dataclasses.dataclass
class HttpCall:
    """One HTTP connection that the code made.

    Attributes:
        host: The host of the connection.
        port: The port of the connection.
        timeout: The timeout of the connection.
        requests: The method and the path of each request.
        taken: The number of body bytes that the code read.
    """

    host: str
    port: int
    timeout: Any
    requests: list[tuple[str, str]] = dataclasses.field(
        default_factory=list[tuple[str, str]]
    )
    taken: int = 0


class FakeResponse:
    """Model the answer of ``HTTPConnection.getresponse``."""

    def __init__(self, status: int, body: bytes, call: HttpCall) -> None:
        """Keep the status, the body and the record of the call.

        Args:
            status: The HTTP status.
            body: The bytes of the body.
            call: The record that counts the bytes of each read.
        """
        self.status = status
        self.reason = "OK" if status == 200 else "Error"
        self._body = body
        self._call = call

    def read(self, amt: int | None = None) -> bytes:
        """Return the next bytes of the body.

        Args:
            amt: The maximum number of bytes. None gives all bytes.

        Returns:
            The bytes. A second full read gives no bytes.
        """
        size = len(self._body) if amt is None or amt < 0 else amt
        data, self._body = self._body[:size], self._body[size:]
        self._call.taken += len(data)
        return data

    def getheader(self, name: str, default: Any = None) -> Any:
        """Return the default, because the fake has no header.

        Args:
            name: The name of the header.
            default: The value to return.

        Returns:
            The default value.
        """
        return default

    def close(self) -> None:
        """Do nothing, as a closed answer does."""

    def __enter__(self) -> FakeResponse:
        """Return the answer for a ``with`` block."""
        return self

    def __exit__(self, *exc: object) -> None:
        """End a ``with`` block.

        Args:
            *exc: The error of the block, if there is one.
        """


class FakeConnection:
    """Model one ``http.client.HTTPConnection``."""

    def __init__(self, call: HttpCall, answer: Answer) -> None:
        """Keep the record of the call and the answer to give.

        Args:
            call: The record of this connection.
            answer: The status and the body, or the error to raise.
        """
        self.call = call
        self.answer = answer

    def connect(self) -> None:
        """Raise the error of a port that does not answer.

        Raises:
            OSError: If the answer is such an error.
        """
        if isinstance(self.answer, OSError):
            raise self.answer

    def request(
        self,
        method: str,
        url: str,
        body: Any = None,
        headers: Any = None,
        **kw: Any,
    ) -> None:
        """Record one request.

        Args:
            method: The HTTP method.
            url: The path of the request.
            body: The body of the request.
            headers: The headers of the request.
            **kw: Other named values of the real function.
        """
        self.call.requests.append((method, url))
        self.connect()

    def getresponse(self) -> FakeResponse:
        """Return the answer.

        Returns:
            The fake answer.

        Raises:
            BaseException: If the answer is an error.
        """
        if isinstance(self.answer, BaseException):
            raise self.answer
        status, body = self.answer
        return FakeResponse(status, body, self.call)

    def close(self) -> None:
        """Do nothing, as a closed connection does."""


class HttpFake:
    """Model ``http.client.HTTPConnection`` with one answer for each port."""

    def __init__(self) -> None:
        """Start with no answer, so each request gets a refusal."""
        self.answers: dict[int, Answer] = {}
        self.calls: list[HttpCall] = []

    def __call__(
        self,
        host: str,
        port: int | None = None,
        timeout: Any = None,
        *rest: Any,
        **kw: Any,
    ) -> FakeConnection:
        """Record one connection and return its fake.

        Args:
            host: The host, with or without ``:port``.
            port: The port.
            timeout: The timeout of the connection.
            *rest: Other values of the real class.
            **kw: Other named values of the real class.

        Returns:
            The fake connection.
        """
        name, _, tail = host.partition(":")
        number = int(port if port is not None else tail or 80)
        call = HttpCall(name, number, timeout)
        self.calls.append(call)
        answer = self.answers.get(number, ConnectionRefusedError())
        return FakeConnection(call, answer)

    def ports(self) -> set[int]:
        """Return the ports of all connections."""
        return {call.port for call in self.calls}
