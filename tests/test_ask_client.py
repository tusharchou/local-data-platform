"""The model clients of ``ldp ask``: the scripted one, the cassette files, and the wrapper over the ``anthropic`` SDK.

The first half needs nothing but the package. It tests the scripted client, the cassette files, and the wrapper with a
stand-in for the SDK module, so it runs in every environment. The second half needs the ``llm`` extra and skips without
it. It runs the real SDK against ``tests/ask_server.py``, a server on 127.0.0.1 that answers from a script, so what is
tested is what the SDK puts on the wire and how the wrapper reads the answers, and it runs ``ldp ask`` over that
connection. Nothing here reaches beyond the loopback interface, and the only credential is a placeholder that the
server never looks at.
"""

from __future__ import annotations

import json
import os
import sys
import types
from pathlib import Path

import pytest

from local_data_platform.ask.client import (
    CASSETTE_FORMAT,
    INSTALL_HINT,
    NO_CREDENTIALS,
    AnthropicClient,
    CassetteExhausted,
    CredentialsNotFound,
    ModelAuthError,
    ModelError,
    ModelRequestError,
    ModelUnavailable,
    RecordingClient,
    ReplayClient,
    import_anthropic,
    read_cassette,
)
from local_data_platform.exceptions import ConfigError, EngineNotFound, LDPError
from tests.ask_server import Answer, FakeAPI, failure, message
from tests.ask_lake import SENTINEL, final, reply, text, thinking, tool_use, usage

PLACEHOLDER = "placeholder-not-a-key"
REQUEST = {"model": "claude-opus-5-5", "max_tokens": 100, "messages": [{"role": "user", "content": "hi"}]}
CASSETTES = Path(__file__).parent / "data" / "ask"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch, tmp_path):
    """No key, no sign-in, no proxy and no ``~/.config`` of the person who runs the tests."""
    for name in [name for name in os.environ if name.startswith("ANTHROPIC_") or name.lower().endswith("_proxy")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    for name in ("HOME", "APPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(tmp_path / "home"))


# --------------------------------------------------------------------------- the scripted client


def test_replay_gives_the_responses_in_order_and_keeps_a_copy_of_each_request():
    client = ReplayClient([reply(text("one")), reply(text("two"))])

    first = client.create({"messages": [1]})
    second = client.create({"messages": [1, 2]})

    assert [first["content"][0]["text"], second["content"][0]["text"]] == ["one", "two"]
    assert client.requests == [{"messages": [1]}, {"messages": [1, 2]}]


def test_a_request_is_copied_when_it_is_made_so_a_change_to_it_later_is_not_in_the_record():
    client = ReplayClient([reply(text("one"))])
    request = {"messages": [{"role": "user", "content": [{"type": "text", "text": "q"}]}]}

    client.create(request)
    request["messages"].append({"role": "assistant", "content": []})
    request["messages"][0]["content"][0]["text"] = "changed"

    assert client.requests == [{"messages": [{"role": "user", "content": [{"type": "text", "text": "q"}]}]}]


def test_the_responses_are_copied_so_a_change_to_the_script_after_the_client_is_made_does_not_reach_it():
    script = [reply(text("one"))]
    client = ReplayClient(script)
    script[0]["content"][0]["text"] = "changed"

    assert client.create({})["content"][0]["text"] == "one"


def test_an_exception_in_the_script_is_raised_in_place_of_a_response_and_the_next_response_follows():
    client = ReplayClient([ModelUnavailable("overloaded"), reply(text("after"))])

    with pytest.raises(ModelUnavailable, match="overloaded"):
        client.create({})

    assert client.create({})["content"][0]["text"] == "after" and len(client.requests) == 2


def test_asking_for_more_turns_than_there_are_responses_says_how_many_there_are():
    client = ReplayClient([reply(text("one"))])
    client.create({})

    with pytest.raises(CassetteExhausted) as stop:
        client.create({})

    assert str(stop.value) == "the cassette has 1 responses, and the run asked for a response to turn 2"
    assert stop.value.kind == "cassette" and isinstance(stop.value, ModelError) and isinstance(stop.value, LDPError)
    assert len(client.requests) == 2  # the request that could not be answered is in the record


def test_a_client_can_be_made_from_a_cassette_file():
    client = ReplayClient.from_file(CASSETTES / "refusal.json")

    assert client.create({})["stop_reason"] == "refusal"


# --------------------------------------------------------------------------- reading a cassette


def write(path, data) -> Path:
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return path


BAD_FORMAT = f'its "format" is not {CASSETTE_FORMAT!r}'


@pytest.mark.parametrize("content, problem", [
    ({"format": "other/1", "responses": []}, BAD_FORMAT),
    ({"responses": []}, BAD_FORMAT),
    (["not", "a", "dict"], BAD_FORMAT),
    ({"format": CASSETTE_FORMAT}, 'its "responses" is not a list of messages'),
    ({"format": CASSETTE_FORMAT, "responses": {"a": 1}}, 'its "responses" is not a list of messages'),
    ({"format": CASSETTE_FORMAT, "responses": ["text"]}, 'its "responses" is not a list of messages'),
    ({"format": CASSETTE_FORMAT, "responses": [{"content": []}, {"role": "assistant"}]},
     'response 2 has no "content" list'),
    ({"format": CASSETTE_FORMAT, "responses": [{"content": "text"}]}, 'response 1 has no "content" list'),
])
def test_a_file_that_is_not_a_cassette_is_refused_and_the_message_says_why(tmp_path, content, problem):
    path = write(tmp_path / "c.json", content)

    with pytest.raises(ConfigError) as stop:
        read_cassette(path)

    assert str(stop.value) == f"{path} is not an ldp ask cassette: {problem}"


def test_a_file_that_is_missing_unreadable_or_not_json_is_refused_with_its_own_message(tmp_path):
    with pytest.raises(ConfigError, match="cannot read the cassette .*missing.json: No such file or directory"):
        read_cassette(tmp_path / "missing.json")
    with pytest.raises(ConfigError, match="cannot read the cassette .*: Is a directory"):
        read_cassette(tmp_path)
    with pytest.raises(ConfigError, match="is not JSON: Expecting property name"):
        read_cassette(write(tmp_path / "bad.json", "{not json"))
    with pytest.raises(ConfigError, match="is not JSON"):
        read_cassette(write(tmp_path / "empty.json", ""))


def test_a_cassette_may_have_more_keys_than_the_loop_reads_and_gives_its_responses(tmp_path):
    body = {"format": CASSETTE_FORMAT, "model": "m", "note": "written by hand", "question": "q",
            "responses": [reply(text("a")), reply(text("b"))]}

    assert read_cassette(write(tmp_path / "c.json", body)) == body["responses"]


# --------------------------------------------------------------------------- recording


def test_recording_saves_the_cassette_after_each_response_with_a_header_a_reader_can_use(tmp_path):
    path = tmp_path / "deeper" / "folder" / "c.json"
    client = RecordingClient(ReplayClient([reply(text("one")), reply(text("two"))]), path, model="claude-opus-5-5",
                             prompt_version="ask-1")
    assert not path.exists() and not path.parent.exists()  # nothing is written before the first response

    client.create({"messages": ["a"]})
    after_one = json.loads(path.read_text())
    client.create({"messages": ["a", "b"]})
    after_two = json.loads(path.read_text())

    assert [data["format"] for data in (after_one, after_two)] == [CASSETTE_FORMAT] * 2
    assert (after_two["model"], after_two["prompt_version"]) == ("claude-opus-5-5", "ask-1")
    assert [len(data["responses"]) for data in (after_one, after_two)] == [1, 2]
    assert [item["content"][0]["text"] for item in after_two["responses"]] == ["one", "two"]
    assert sorted(item.name for item in path.parent.iterdir()) == ["c.json"]  # no temporary file is left
    assert read_cassette(path) == after_two["responses"]  # and what it saved reads back as a cassette


def test_a_cassette_holds_the_responses_and_never_a_request_or_a_result_that_a_tool_returned(tmp_path):
    path = tmp_path / "c.json"
    client = RecordingClient(ReplayClient([reply(text("an answer"))]), path)

    client.create({"messages": [{"role": "user", "content": [{"type": "tool_result", "content": SENTINEL}]}]})

    assert SENTINEL not in path.read_text() and "tool_result" not in path.read_text()
    assert sorted(json.loads(path.read_text())) == ["format", "model", "prompt_version", "responses"]


def test_the_client_gives_back_the_response_of_the_client_it_wraps_and_saves_a_copy_of_it(tmp_path):
    path = tmp_path / "c.json"
    inner = ReplayClient([reply(text("one")), reply(text("two"))])
    client = RecordingClient(inner, path)

    given = client.create({})
    given["content"][0]["text"] = "changed by the loop"
    client.create({})  # the file is written again, and the first response is still as the API gave it

    saved = json.loads(path.read_text())["responses"]
    assert [item["content"][0]["text"] for item in saved] == ["one", "two"]
    assert client.inner is inner


def test_an_error_of_the_wrapped_client_is_raised_and_the_responses_before_it_stay_saved(tmp_path):
    path = tmp_path / "c.json"
    client = RecordingClient(ReplayClient([reply(text("one")), ModelUnavailable("down")]), path)
    client.create({})

    with pytest.raises(ModelUnavailable, match="down"):
        client.create({})

    assert len(json.loads(path.read_text())["responses"]) == 1


@pytest.mark.parametrize("content", ['{"keep": "me"}', "plain text, not json", "[]", ""])
def test_a_file_that_is_not_a_cassette_is_never_overwritten_and_the_message_says_so(tmp_path, content):
    path = write(tmp_path / "notes.json", content)

    with pytest.raises(ConfigError, match="exists and is not an ldp ask cassette, so --record will not overwrite it"):
        RecordingClient(ReplayClient([reply(text("one"))]), path)

    assert path.read_text() == content and sorted(item.name for item in tmp_path.iterdir()) == ["notes.json"]


def test_a_directory_is_not_a_cassette_either(tmp_path):
    with pytest.raises(ConfigError, match="is not an ldp ask cassette"):
        RecordingClient(ReplayClient([]), tmp_path)


def test_an_older_cassette_is_kept_until_the_first_response_and_then_replaced(tmp_path):
    older = {"format": CASSETTE_FORMAT, "responses": [reply(text("old")), reply(text("older"))]}
    path = write(tmp_path / "c.json", older)
    client = RecordingClient(ReplayClient([reply(text("new"))]), path)
    assert len(json.loads(path.read_text())["responses"]) == 2

    client.create({})

    assert [item["content"][0]["text"] for item in json.loads(path.read_text())["responses"]] == ["new"]


def test_a_response_that_cannot_be_written_leaves_the_file_as_it_was_and_no_temporary_file(tmp_path):
    path = write(tmp_path / "c.json", {"format": CASSETTE_FORMAT, "responses": [reply(text("old"))]})
    before = path.read_text()
    client = RecordingClient(ReplayClient([{"content": [object()]}]), path)

    with pytest.raises(TypeError):
        client.create({})

    assert path.read_text() == before and sorted(item.name for item in tmp_path.iterdir()) == ["c.json"]


# --------------------------------------------------------------------------- the errors


def test_the_errors_have_a_kind_that_says_what_to_do_and_are_all_ldp_errors_that_print_on_one_line():
    errors = {ModelAuthError: "auth", ModelRequestError: "request", ModelUnavailable: "unavailable",
              CassetteExhausted: "cassette", ModelError: "error"}

    for error_type, kind in errors.items():
        error = error_type("the message")
        assert error.kind == kind and isinstance(error, ModelError) and isinstance(error, LDPError)
        assert (error.status_code, error.request_id) == (None, None)
    error = ModelAuthError("x", status_code=401, request_id="req_9")
    assert (error.status_code, error.request_id, str(error)) == (401, "req_9", "x")
    assert ModelUnavailable("x").status_code is None and ModelUnavailable("x").request_id is None
    assert not issubclass(CredentialsNotFound, ModelError) and issubclass(CredentialsNotFound, LDPError)


# --------------------------------------------------------------------------- the wrapper, with a stand-in for the SDK


class AnthropicError(Exception):
    """The base of the stand-in's errors, as ``anthropic.AnthropicError`` is of the SDK's."""


class APIStatusError(AnthropicError):
    """What the SDK raises for a 4xx or 5xx answer: the status, the parsed body and the id of the request."""

    def __init__(self, status_code, text="", *, body=None, request_id=None):
        super().__init__(text)
        self.status_code, self.message, self.body, self.request_id = status_code, text, body, request_id


class APIConnectionError(AnthropicError):
    """What the SDK raises when it cannot reach the API."""

    def __init__(self, text="Connection error."):
        super().__init__(text)
        self.message = text


class Raw:
    """What ``with_raw_response.create`` gives: an object with the HTTP response and the request id."""

    def __init__(self, body, request_id="req_stub_1", *, not_json=False):
        self.request_id = request_id
        self.http_response = types.SimpleNamespace(json=self._json)
        self._body, self._not_json = body, not_json

    def _json(self):
        if self._not_json:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._body


def stub_sdk(monkeypatch, *outcomes, api_key=PLACEHOLDER, auth_token=None, credentials=None, fail_to_load=None):
    """An ``anthropic`` module that has the names the wrapper looks at and no API.

    ``outcomes`` are what each call of ``with_raw_response.create`` does: an exception is raised, anything else is
    given back. The module keeps the options that the client was made with in ``options`` and the requests in ``calls``.
    """
    module = types.ModuleType("anthropic")

    class Anthropic:
        def __init__(self, **options):
            if fail_to_load:
                raise AnthropicError(fail_to_load)
            module.options = options
            self.api_key, self.auth_token, self.credentials = api_key, auth_token, credentials
            self.beta = types.SimpleNamespace(messages=types.SimpleNamespace(
                with_raw_response=types.SimpleNamespace(create=self._create)))

        @staticmethod
        def _create(**request):
            module.calls.append(request)
            outcome = outcomes[len(module.calls) - 1]
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

    module.Anthropic, module.AnthropicError = Anthropic, AnthropicError
    module.APIStatusError, module.APIConnectionError = APIStatusError, APIConnectionError
    module.options, module.calls = None, []
    monkeypatch.setitem(sys.modules, "anthropic", module)
    return module


def test_without_the_package_the_import_says_how_to_install_it(monkeypatch):
    monkeypatch.setitem(sys.modules, "anthropic", None)

    with pytest.raises(EngineNotFound) as stop:
        import_anthropic()

    assert str(stop.value) == ("ask needs the anthropic package, which the llm extra installs. Install it with: "
                               'pip install "local-data-platform[llm]"') and INSTALL_HINT in str(stop.value)
    assert isinstance(stop.value.__cause__, ImportError)


def test_the_wrapper_sends_the_request_as_keywords_and_gives_back_the_body_of_the_answer(monkeypatch):
    answer = reply(text("hi"))
    module = stub_sdk(monkeypatch, Raw(answer))

    client = AnthropicClient(timeout=7, base_url="http://127.0.0.1:1")
    request = {**REQUEST, "betas": ["a-beta"], "fallbacks": "default"}

    assert client.create(request) is answer
    assert module.calls == [request] and module.options == {"max_retries": 2, "timeout": 7,
                                                            "base_url": "http://127.0.0.1:1"}


def test_the_number_of_retries_is_the_one_that_was_asked_for(monkeypatch):
    module = stub_sdk(monkeypatch)

    AnthropicClient(max_retries=0)

    assert module.options == {"max_retries": 0}


def test_without_credentials_the_wrapper_names_the_key_and_the_sign_in_before_any_request(monkeypatch):
    module = stub_sdk(monkeypatch, api_key=None)

    with pytest.raises(CredentialsNotFound) as stop:
        AnthropicClient()

    assert str(stop.value) == NO_CREDENTIALS and "ANTHROPIC_API_KEY" in NO_CREDENTIALS
    assert "ant auth login" in NO_CREDENTIALS and module.calls == []
    assert not isinstance(stop.value, ModelError)


@pytest.mark.parametrize("credentials", [{"api_key": PLACEHOLDER}, {"api_key": None, "auth_token": PLACEHOLDER},
                                         {"api_key": None, "credentials": object()}])
def test_any_one_of_the_credentials_of_the_sdk_is_enough_to_start(monkeypatch, credentials):
    stub_sdk(monkeypatch, **credentials)

    assert isinstance(AnthropicClient(), AnthropicClient)


def test_credentials_that_the_sdk_could_not_load_are_reported_with_its_reason_and_the_ways_to_sign_in(monkeypatch):
    stub_sdk(monkeypatch, fail_to_load="the profile 'work' has no access token")

    with pytest.raises(CredentialsNotFound) as stop:
        AnthropicClient()

    assert str(stop.value).startswith("the Anthropic SDK could not load its credentials: the profile 'work' has no")
    assert str(stop.value).endswith(NO_CREDENTIALS) and isinstance(stop.value.__cause__, Exception)


@pytest.mark.parametrize("status, kind", [(400, ModelRequestError), (404, ModelRequestError), (413, ModelRequestError),
                                          (422, ModelRequestError), (401, ModelAuthError), (403, ModelAuthError),
                                          (429, ModelUnavailable), (500, ModelUnavailable), (503, ModelUnavailable),
                                          (529, ModelUnavailable)])
def test_a_status_error_becomes_the_error_of_its_kind_with_the_status_and_the_request_id(monkeypatch, status, kind):
    error = APIStatusError(status, "raw text", body={"error": {"type": "x", "message": "the API's words"}},
                           request_id="req_abc")
    stub_sdk(monkeypatch, error)

    with pytest.raises(kind) as stop:
        AnthropicClient().create(REQUEST)

    assert type(stop.value) is kind and stop.value.status_code == status and stop.value.request_id == "req_abc"
    assert str(stop.value) == f"the API answered {status}: the API's words (request id req_abc)"
    assert stop.value.__cause__ is None and stop.value.__suppress_context__ is True  # one line, not a chain


def test_the_words_of_a_status_error_come_from_the_body_and_then_from_the_message_of_the_error(monkeypatch):
    no_id = APIStatusError(400, "the SDK's message", body={"unexpected": "shape"})
    empty = APIStatusError(500, "", body=None)
    bad_body = APIStatusError(400, "kept", body={"error": {"message": 12}})
    stub_sdk(monkeypatch, no_id, empty, bad_body)
    client = AnthropicClient()

    with pytest.raises(ModelRequestError) as first:
        client.create(REQUEST)
    with pytest.raises(ModelUnavailable) as second:
        client.create(REQUEST)
    with pytest.raises(ModelRequestError) as third:
        client.create(REQUEST)

    assert str(first.value) == "the API answered 400: the SDK's message" and first.value.request_id is None
    assert str(second.value) == "the API answered 500: " and "request id" not in str(second.value)
    assert str(third.value) == "the API answered 400: kept"


def test_a_connection_error_becomes_unavailable_with_the_reason_of_the_sdk(monkeypatch):
    stub_sdk(monkeypatch, APIConnectionError("Connection error."))

    with pytest.raises(ModelUnavailable) as stop:
        AnthropicClient().create(REQUEST)

    assert str(stop.value) == "the API could not be reached: Connection error." and stop.value.status_code is None
    assert stop.value.__cause__ is None


def test_an_error_that_is_not_the_sdks_is_not_hidden(monkeypatch):
    stub_sdk(monkeypatch, KeyError("a bug of mine"))

    with pytest.raises(KeyError):
        AnthropicClient().create(REQUEST)


@pytest.mark.parametrize("raw", [Raw(None, not_json=True), Raw([1, 2]), Raw({"type": "message"}),
                                 Raw({"content": "text"}), Raw("a string")])
def test_a_200_whose_body_is_not_a_message_is_reported_with_its_request_id_and_not_passed_on(monkeypatch, raw):
    stub_sdk(monkeypatch, raw)

    with pytest.raises(ModelUnavailable) as stop:
        AnthropicClient().create(REQUEST)

    assert str(stop.value) == "the API answered 200 with a body that is not a message, which a proxy in the way can do"
    assert stop.value.request_id == "req_stub_1"


# --------------------------------------------------------------------------- the real SDK, against a local server


@pytest.fixture
def sdk():
    return pytest.importorskip("anthropic")


def client_for(api, **options):
    return AnthropicClient(base_url=api.url, api_key=PLACEHOLDER, max_retries=options.pop("max_retries", 0), **options)


def test_the_request_goes_to_the_beta_endpoint_with_the_header_and_the_body_that_the_loop_built(sdk):
    from local_data_platform.ask.loop import AskOptions, build_request

    request = build_request(AskOptions(), [{"name": "query", "description": "d", "strict": True,
                                            "input_schema": {"type": "object", "properties": {}}}],
                            [{"role": "user", "content": [{"type": "text", "text": "q"}]}])
    with FakeAPI(message(reply(text("hi")))) as api:
        client_for(api).create(request)

    [seen] = api.received
    assert (seen.method, seen.path) == ("POST", "/v1/messages?beta=true")
    assert seen.headers["anthropic-beta"] == "server-side-fallback-2026-07-01"
    assert seen.headers["x-api-key"] == PLACEHOLDER and seen.headers["anthropic-version"] == "2023-06-01"
    assert seen.headers["content-type"] == "application/json"
    assert seen.body == {key: value for key, value in request.items() if key != "betas"}  # the SDK changed nothing
    assert seen.body["fallbacks"] == "default" and seen.body["tools"][0]["strict"] is True
    assert seen.body["cache_control"] == {"type": "ephemeral"} and "thinking" not in seen.body


def test_the_strict_schemas_are_what_the_sdk_makes_of_the_schemas_of_the_tools(sdk, tmp_path):
    transform = getattr(sdk, "transform_schema", None)
    if transform is None:
        pytest.skip("this version of the anthropic package has no transform_schema")
    from local_data_platform.ask.prompts import ANSWER_SCHEMA, strict_schema
    from local_data_platform.mcp_server.tools import LakeTools
    from tests.ask_lake import build_lake

    lake = build_lake(tmp_path)
    with LakeTools.from_sources([lake.configs], iceberg_audit=False, audit_path=tmp_path / "a.jsonl") as served:
        specs = served.tool_specs()

    assert len(specs) == 10
    for spec in specs:
        assert strict_schema(spec.input_schema) == transform(spec.input_schema), spec.name
    assert transform(ANSWER_SCHEMA) == ANSWER_SCHEMA  # the output format is already in the form that the API takes


def test_the_answer_is_what_the_api_sent_down_to_a_block_and_a_field_that_the_sdk_does_not_know(sdk):
    declined = {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-sonnet-5-5"}}
    iterations = [{"type": "message", "model": "claude-opus-5-5"},
                  {"type": "fallback_message", "model": "claude-sonnet-5-5"}]
    answer = reply(thinking("a thought", "c2lnbmF0dXJl"), {"type": "redacted_thinking", "data": "RW5jcnlwdGVk"},
                   text("hello"), declined, {"type": "internal_trace", "data": {"any": ["thing"]}},
                   tool_use("list_tables", "toolu_1"), usage_=usage(10, 5, iterations=iterations))
    answer["a_field_of_the_future"] = {"nested": [1, 2, {"three": None}]}
    with FakeAPI(message(answer)) as api:
        got = client_for(api).create(REQUEST)

    assert got == answer and json.dumps(got, sort_keys=True) == json.dumps(answer, sort_keys=True)


def test_the_sdk_reads_no_model_of_the_answer_so_no_warning_is_raised_for_an_unknown_block(sdk):
    import warnings

    answer = reply({"type": "a_block_of_the_future", "x": 1}, text("t"))
    with FakeAPI(message(answer)) as api:
        client = client_for(api)
        with warnings.catch_warnings():
            warnings.simplefilter("error")  # the serializer of pydantic warns about a block that it does not know
            got = client.create(REQUEST)

    assert got == answer


@pytest.mark.parametrize("status, kind, kind_name", [
    (401, ModelAuthError, "authentication_error"), (403, ModelAuthError, "permission_error"),
    (400, ModelRequestError, "invalid_request_error"), (404, ModelRequestError, "not_found_error"),
    (413, ModelRequestError, "request_too_large"), (429, ModelUnavailable, "rate_limit_error"),
    (500, ModelUnavailable, "api_error"), (529, ModelUnavailable, "overloaded_error")])
def test_an_error_answer_becomes_the_error_of_its_kind_with_the_words_and_the_request_id_of_the_api(
        sdk, status, kind, kind_name):
    with FakeAPI(failure(status, kind_name, "the words of the API", request_id="req_011CWwire")) as api:
        with pytest.raises(kind) as stop:
            client_for(api).create(REQUEST)

    assert str(stop.value) == f"the API answered {status}: the words of the API (request id req_011CWwire)"
    assert (stop.value.status_code, stop.value.request_id) == (status, "req_011CWwire")
    assert len(api.received) == 1  # an error that retrying cannot fix, or max_retries=0, is sent once


def test_a_busy_api_is_retried_by_the_sdk_and_the_answer_that_follows_is_returned(sdk):
    busy = {"retry-after-ms": "1"}
    answer = reply(text("done"))
    with FakeAPI(failure(529, "overloaded_error", "Overloaded", **busy), failure(429, "rate_limit_error", "Slow down",
                                                                                 **busy), message(answer)) as api:
        got = client_for(api, max_retries=2).create(REQUEST)

    assert got == answer and len(api.received) == 3 and api.unscripted == 0


def test_when_the_retries_are_used_up_the_last_error_is_the_one_that_is_reported(sdk):
    busy = {"retry-after-ms": "1"}
    with FakeAPI(failure(529, "overloaded_error", "first", **busy), failure(529, "overloaded_error", "second", **busy),
                 failure(529, "overloaded_error", "third", **busy)) as api:
        with pytest.raises(ModelUnavailable, match="the API answered 529: second"):
            client_for(api, max_retries=1).create(REQUEST)

    assert len(api.received) == 2 and len(api.answers) == 1  # one retry, and the third answer was not asked for


def test_a_bad_request_is_not_retried(sdk):
    refused = failure(400, "invalid_request_error", "tools.0.strict: not allowed")
    with FakeAPI(refused, message(reply(text("x")))) as api:
        with pytest.raises(ModelRequestError, match="tools.0.strict: not allowed"):
            client_for(api, max_retries=3).create(REQUEST)

    assert len(api.received) == 1


def test_a_server_that_is_not_listening_is_reported_as_one_that_could_not_be_reached(sdk):
    api = FakeAPI().start()
    url = api.url
    api.stop()

    with pytest.raises(ModelUnavailable, match="^the API could not be reached: Connection error.$"):
        AnthropicClient(base_url=url, api_key=PLACEHOLDER, max_retries=0).create(REQUEST)


def test_a_200_with_a_page_in_place_of_a_message_is_reported_and_not_passed_on(sdk):
    page = Answer(200, raw=b"<html>Sign in to the proxy</html>", content_type="text/html",
                  headers={"request-id": "req_proxy"})
    with FakeAPI(page) as api:
        with pytest.raises(ModelUnavailable, match="a body that is not a message") as stop:
            client_for(api).create(REQUEST)

    assert stop.value.request_id == "req_proxy"


def test_with_the_real_sdk_and_no_credentials_the_wrapper_says_so_before_any_request(sdk, tmp_path):
    with FakeAPI() as api:
        with pytest.raises(CredentialsNotFound) as stop:
            AnthropicClient(base_url=api.url)

    assert str(stop.value) == NO_CREDENTIALS and api.received == []


def test_the_key_and_the_token_of_the_environment_are_found_and_sent_in_their_own_headers(sdk, monkeypatch):
    answer = reply(text("hi"))
    with FakeAPI(message(answer), message(answer)) as api:
        monkeypatch.setenv("ANTHROPIC_API_KEY", PLACEHOLDER)
        AnthropicClient(base_url=api.url).create(REQUEST)
        monkeypatch.delenv("ANTHROPIC_API_KEY")
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "placeholder-token")
        AnthropicClient(base_url=api.url).create(REQUEST)

    keyed, tokened = api.received
    assert keyed.headers["x-api-key"] == PLACEHOLDER and "authorization" not in keyed.headers
    assert tokened.headers["authorization"] == "Bearer placeholder-token" and "x-api-key" not in tokened.headers


# --------------------------------------------------------------------------- ldp ask over that connection


@pytest.fixture
def lake(tmp_path):
    from tests.ask_lake import build_lake
    return build_lake(tmp_path / "data")


def ldp(capsys, lake, *arguments):
    from local_data_platform.cli import main
    code = main(["ask", "--config", str(lake.configs), *arguments, "how", "is", "it"])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.fixture
def over_http(sdk, monkeypatch):
    """Point the SDK at a fake API through the environment, as a person would point it at a gateway."""
    def start(*answers):
        api = FakeAPI(*answers).start()
        monkeypatch.setenv("ANTHROPIC_BASE_URL", api.url)
        monkeypatch.setenv("ANTHROPIC_API_KEY", PLACEHOLDER)
        started.append(api)
        return api

    started: list[FakeAPI] = []
    yield start
    for api in started:
        api.stop()


COUNT = "SELECT count(*) AS n FROM gold.gold_orders"
TOP = "SELECT restaurant, orders FROM gold.gold_orders ORDER BY orders DESC LIMIT 2"


def test_ldp_ask_runs_a_question_over_http_and_prints_the_answer_of_its_own_run(over_http, lake, capsys):
    api = over_http(message(reply(tool_use("query", "toolu_1", sql=COUNT))),
                    message(final(answer="There are four rows.", sql=COUNT)))

    code, out, err = ldp(capsys, lake)

    assert code == 0 and "ldp ask:" not in err and "Traceback" not in err and api.unscripted == 0
    assert "SELECT count(*) AS n FROM gold.gold_orders" in out and "(1 row)" in out
    assert "There are four rows." in out and out.count("Asked claude-opus-5-5") == 1
    first, second = (item.body for item in api.received)
    assert [item.path for item in api.received] == ["/v1/messages?beta=true"] * 2
    assert second["messages"][:len(first["messages"])] == first["messages"]  # the history only grows, on the wire too
    [result] = second["messages"][-1]["content"]
    assert (result["type"], result["tool_use_id"]) == ("tool_result", "toolu_1")
    assert '"rows":[[4]]' in result["content"]


def test_with_no_rows_no_value_of_a_table_is_in_a_byte_that_goes_over_the_connection(over_http, lake, capsys):
    script = [reply(tool_use("list_tables")), reply(tool_use("describe_table", table="gold.gold_orders")),
              reply(tool_use("sample_rows", table="gold.gold_orders")),
              reply(tool_use("query", sql="SELECT CAST(restaurant AS INTEGER) FROM gold.gold_orders")),
              reply(tool_use("query", sql=TOP)), final(answer="The biggest.", sql=TOP)]
    api = over_http(*map(message, script))

    code, out, _ = ldp(capsys, lake, "--no-rows")

    wire = b"".join(item.raw for item in api.received)
    assert code == 0 and api.unscripted == 0 and len(api.received) == 6
    assert SENTINEL.encode() not in wire and b"Chai Corner" not in wire
    assert SENTINEL in out  # what is printed is the run of LDP itself, over the real rows


def test_the_same_questions_without_no_rows_do_send_the_values_which_is_what_the_test_above_looks_for(
        over_http, lake, capsys):
    script = [reply(tool_use("sample_rows", table="gold.gold_orders")), reply(tool_use("query", sql=TOP)),
              final(answer="The biggest.", sql=TOP)]
    api = over_http(*map(message, script))

    code, _, _ = ldp(capsys, lake)

    wire = b"".join(item.raw for item in api.received)
    assert code == 0 and SENTINEL.encode() in wire and b"Chai Corner" in wire


def test_a_401_from_the_api_ends_the_run_on_one_line_with_exit_status_1_and_no_traceback(over_http, lake, capsys):
    api = over_http(failure(401, "authentication_error", "invalid x-api-key", request_id="req_011CWauth"))

    code, out, err = ldp(capsys, lake)

    assert code == 1 and out == "" and "Traceback" not in err
    assert "ldp ask: the API answered 401: invalid x-api-key (request id req_011CWauth)" in err
    assert len(api.received) == 1


def test_a_refusal_over_the_connection_ends_the_run_cleanly(over_http, lake, capsys):
    details = {"type": "refusal", "category": "cyber", "explanation": "No.", "recommended_model": None}
    over_http(message(reply(stop_reason="refusal", stop_details=details)))

    code, out, err = ldp(capsys, lake)

    assert code == 1 and out == "" and "ldp ask: the model declined to answer in the category cyber: No." in err


def test_a_fallback_answer_is_echoed_back_as_the_documented_rule_says_and_the_sdk_does_not_change_it(
        over_http, lake, capsys):
    declined = {"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-sonnet-5-5"}}
    trace = {"type": "internal_trace", "data": "x"}
    served = usage(iterations=[{"type": "message", "model": "claude-opus-5-5"},
                               {"type": "fallback_message", "model": "claude-sonnet-5-5"}])
    first = reply(thinking("declined"), tool_use("list_tables", "toolu_declined"), text("partial"), trace, declined,
                  thinking("kept", "a2VwdA=="), tool_use("list_tables", "toolu_kept"), model="claude-sonnet-5-5",
                  usage_=served)
    api = over_http(message(first), message(final(outcome="cannot_answer", answer="x", missing="y",
                                                  model="claude-sonnet-5-5")))

    code, out, _ = ldp(capsys, lake)

    sent = api.received[1].body["messages"][1]["content"]
    assert [block["type"] for block in sent] == ["text", "fallback", "thinking", "tool_use"]
    assert sent[1] == declined and sent[2]["signature"] == "a2VwdA==" and sent[3]["id"] == "toolu_kept"
    assert code == 1 and "A refusal fell back, and claude-sonnet-5-5 served the last turn." in out


def test_ldp_ask_without_credentials_and_with_the_real_sdk_says_how_to_sign_in_and_exits_with_1(sdk, lake, capsys):
    from local_data_platform.cli import main

    code = main(["ask", "--config", str(lake.configs), "any", "question"])

    captured = capsys.readouterr()
    assert code == 1 and captured.out == "" and "Traceback" not in captured.err
    assert "ANTHROPIC_API_KEY" in captured.err and "ant auth login" in captured.err
