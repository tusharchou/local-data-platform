"""The model client: the one method the loop calls, the wrapper over the ``anthropic`` SDK, and the scripted client.

The loop (:mod:`local_data_platform.ask.loop`) talks to a :class:`ModelClient`, an object with one method,
``create(request) -> response``, where both are the plain JSON dicts of the Messages API. It never sees an SDK type, so
the loop, the scripted client and the recorded cassettes all work without the SDK being installed.

* :class:`AnthropicClient` is the real one. It imports ``anthropic`` when it is made, which is the one place that
  needs the ``llm`` extra, calls ``client.beta.messages.with_raw_response.create`` without streaming, and gives back the
  JSON body of the answer as the API sent it. The SDK parses nothing, so no SDK type can drop a field or a block that
  it does not know, and the history of a run stays what the model wrote, but for the rule of the loop for a response
  that fell back to another model. It turns the SDK's errors into the :class:`ModelError` family.
* :class:`ReplayClient` answers from a list of responses, in order, and keeps a copy of every request it was given. It
  is the scripted client of the tests and what ``ldp ask --replay FILE`` runs on.
* :class:`RecordingClient` wraps another client and saves its responses as a cassette, which ``--replay`` reads.

A cassette holds the responses of the model and no request, so it holds no result that a tool returned. What the model
wrote in a response can still quote a value that it read.
"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Protocol

from local_data_platform.exceptions import ConfigError, EngineNotFound, LDPError

INSTALL_HINT = 'pip install "local-data-platform[llm]"'
CASSETTE_FORMAT = "ldp-ask-cassette/1"
NO_CREDENTIALS = ("ask found no Anthropic credentials. Set the ANTHROPIC_API_KEY environment variable to an API "
                  "key, or sign in with the browser by running: ant auth login")


class ModelClient(Protocol):
    """What the loop needs from a model: one request in, one response out, both as plain JSON dicts."""

    def create(self, request: dict[str, Any]) -> dict[str, Any]:
        """Send one Messages API request and return the response message as a dict.

        Raises:
            ModelError: If the model could not be asked or the API refused the request.
        """
        ...


class ModelError(LDPError):
    """The model could not be asked, or the API refused the request.

    Attributes:
        kind: ``auth``, ``request``, ``unavailable`` or ``cassette``, which says what to do about it.
        status_code: The HTTP status of the API's answer, when there was one.
        request_id: The API's id of the request, which Anthropic's support asks for.
    """

    kind = "error"

    def __init__(self, message: str, *, status_code: int | None = None, request_id: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.request_id = request_id


class ModelAuthError(ModelError):
    """The API did not accept the credentials (401), or they may not use the model (403)."""

    kind = "auth"


class ModelRequestError(ModelError):
    """The API refused the request itself (400, 404, 413 or 422), so asking again will not help."""

    kind = "request"


class ModelUnavailable(ModelError):
    """The API could not be reached, or was rate limited, overloaded or failing, after the SDK's retries."""

    kind = "unavailable"


class CassetteExhausted(ModelError):
    """A replay was asked for more turns than its cassette has responses."""

    kind = "cassette"


class CredentialsNotFound(LDPError):
    """There is no API key, token or sign-in for the Anthropic API."""


def import_anthropic() -> Any:
    """Import ``anthropic`` or raise :class:`EngineNotFound` with an install hint."""
    try:
        import anthropic
    except ImportError as error:
        raise EngineNotFound(f"ask needs the anthropic package, which the llm extra installs. Install it with: "
                             f"{INSTALL_HINT}") from error
    return anthropic


def _api_message(error: Any) -> str:
    body = getattr(error, "body", None)
    detail = body.get("error") if isinstance(body, dict) else None
    if isinstance(detail, dict) and isinstance(detail.get("message"), str):
        return detail["message"]
    return str(getattr(error, "message", "") or error)


class AnthropicClient:
    """The Messages API through the ``anthropic`` SDK, as a :class:`ModelClient`.

    Args:
        max_retries: How many times the SDK retries a request that failed with a connection error, 429, 5xx or 529,
            which it does with a delay that grows each time.
        **options: Passed to ``anthropic.Anthropic``, such as ``timeout`` or ``base_url``. The credentials are not
            passed: the SDK looks for ``ANTHROPIC_API_KEY``, ``ANTHROPIC_AUTH_TOKEN`` or a profile that
            ``ant auth login`` saved, in that order.

    Raises:
        EngineNotFound: If the ``anthropic`` package is not installed.
        CredentialsNotFound: If the SDK found no credentials, or could not read the ones that it found. It says so
            before any request, which the SDK itself would only do when the first request is built.
    """

    def __init__(self, *, max_retries: int = 2, **options: Any) -> None:
        sdk = import_anthropic()
        self._sdk = sdk
        try:
            self._client = sdk.Anthropic(max_retries=max_retries, **options)
        except sdk.AnthropicError as error:
            raise CredentialsNotFound(f"the Anthropic SDK could not load its credentials: {error}. "
                                      f"{NO_CREDENTIALS}") from error
        if not (self._client.api_key or self._client.auth_token or self._client.credentials):
            raise CredentialsNotFound(NO_CREDENTIALS)

    def create(self, request: dict[str, Any]) -> dict[str, Any]:
        """Send the request and return the JSON body of the answer, which is the message as the API sent it.

        The request goes through ``client.beta.messages.with_raw_response.create``, so the SDK retries it as it does
        any request, and the body is read from the HTTP response without being parsed into an SDK type.

        Raises:
            ModelAuthError: The API answered 401 or 403.
            ModelRequestError: The API answered 400, 404, 413 or 422.
            ModelUnavailable: The API could not be reached, answered 429 or 5xx after the retries, or answered with a
                body that is not a message.
        """
        sdk = self._sdk
        try:
            raw = self._client.beta.messages.with_raw_response.create(**request)
        except sdk.APIStatusError as error:
            code = error.status_code
            text = f"the API answered {code}: {_api_message(error)}"
            if error.request_id:
                text += f" (request id {error.request_id})"
            kind = (ModelAuthError if code in (401, 403) else
                    ModelRequestError if code in (400, 404, 413, 422) else ModelUnavailable)
            raise kind(text, status_code=code, request_id=error.request_id) from None
        except sdk.APIConnectionError as error:
            raise ModelUnavailable(f"the API could not be reached: {error.message}") from None
        try:
            body = raw.http_response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("content"), list):
            raise ModelUnavailable("the API answered 200 with a body that is not a message, which a proxy in the way "
                                   "can do", request_id=raw.request_id)
        return body


class ReplayClient:
    """A scripted client: it answers each request with the next response of a list, and keeps the requests.

    Args:
        responses: The responses to give, in order. An item that is an exception is raised in place of a response, so a
            test can script an API error.

    Attributes:
        requests: A copy of each request, as it was when it was made. The loop only adds to the messages of a run, and a
            copy is what shows that.
    """

    def __init__(self, responses: Iterable[Mapping[str, Any] | BaseException]) -> None:
        self._responses = [item if isinstance(item, BaseException) else copy.deepcopy(dict(item))
                           for item in responses]
        self.requests: list[dict[str, Any]] = []

    @classmethod
    def from_file(cls, path: str | os.PathLike) -> ReplayClient:
        """A client that gives the responses of a cassette. See :func:`read_cassette`."""
        return cls(read_cassette(path))

    def create(self, request: dict[str, Any]) -> dict[str, Any]:
        self.requests.append(copy.deepcopy(request))
        turn = len(self.requests)
        if turn > len(self._responses):
            raise CassetteExhausted(f"the cassette has {len(self._responses)} responses, and the run asked for a "
                                    f"response to turn {turn}")
        item = self._responses[turn - 1]
        if isinstance(item, BaseException):
            raise item
        return item


def _cassette_problem(data: Any) -> str | None:
    if not isinstance(data, dict) or data.get("format") != CASSETTE_FORMAT:
        return f'its "format" is not {CASSETTE_FORMAT!r}'
    responses = data.get("responses")
    if not isinstance(responses, list) or not all(isinstance(item, dict) for item in responses):
        return 'its "responses" is not a list of messages'
    for number, item in enumerate(responses, start=1):
        if not isinstance(item.get("content"), list):
            return f'response {number} has no "content" list'
    return None


def read_cassette(path: str | os.PathLike) -> list[dict[str, Any]]:
    """The responses of a cassette, in order.

    Raises:
        ConfigError: If the file cannot be read, is not JSON, or is not a cassette.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigError(f"cannot read the cassette {path}: {error.strerror or error}") from None
    except ValueError as error:
        raise ConfigError(f"the cassette {path} is not JSON: {error}") from None
    problem = _cassette_problem(data)
    if problem:
        raise ConfigError(f"{path} is not an ldp ask cassette: {problem}")
    return data["responses"]


class RecordingClient:
    """Wrap a client and save the responses that it gives as a cassette, which ``--replay`` can run again.

    The file is written again after every response, so a run that stops half way leaves the cassette of the turns it
    had. It holds the responses and no request, so no result that a tool returned. A response is what the model said,
    which is its SQL and its answer, and that can quote a value that the model read.

    Args:
        inner: The client to ask.
        path: The cassette file. It may exist only when it is a cassette, so that a wrong path cannot overwrite a file
            that is something else.
        model: The model that is asked for, kept in the file for a reader.
        prompt_version: The version of the system prompt, kept in the file for a reader.

    Raises:
        ConfigError: If ``path`` exists and is not a cassette.
    """

    def __init__(self, inner: ModelClient, path: str | os.PathLike, *, model: str = "", prompt_version: str = ""):
        self.inner = inner
        self.path = Path(path)
        self._header = {"format": CASSETTE_FORMAT, "model": model, "prompt_version": prompt_version}
        self._responses: list[dict[str, Any]] = []
        if self.path.exists():
            try:
                existing = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                existing = None
            if _cassette_problem(existing) is not None:
                raise ConfigError(f"{self.path} exists and is not an ldp ask cassette, so --record will not "
                                  f"overwrite it")

    def create(self, request: dict[str, Any]) -> dict[str, Any]:
        response = self.inner.create(request)
        self._responses.append(copy.deepcopy(response))
        self._save()
        return response

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".cassette-", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump({**self._header, "responses": self._responses}, stream, indent=2, ensure_ascii=False)
                stream.write("\n")
            os.replace(temporary, self.path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise


__all__ = [
    "CASSETTE_FORMAT",
    "INSTALL_HINT",
    "NO_CREDENTIALS",
    "AnthropicClient",
    "CassetteExhausted",
    "CredentialsNotFound",
    "ModelAuthError",
    "ModelClient",
    "ModelError",
    "ModelRequestError",
    "ModelUnavailable",
    "RecordingClient",
    "ReplayClient",
    "import_anthropic",
    "read_cassette",
]
