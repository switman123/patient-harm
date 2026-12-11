"""Fake model clients with the same surfaces our code calls. No network."""

from types import SimpleNamespace


class FakeMessages:
    def __init__(self, responses):
        self.calls = []
        self._responses = list(responses)

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._responses.pop(0)


class FakeAnthropic:
    def __init__(self, *responses):
        self.beta = SimpleNamespace(messages=FakeMessages(responses))

    @property
    def calls(self):
        return self.beta.messages.calls


def claude_response(text="ok", stop_reason="end_turn", model="claude-haiku-5-5", inp=1000, out=200):
    return SimpleNamespace(
        stop_reason=stop_reason,
        stop_details=SimpleNamespace(category="bio") if stop_reason == "refusal" else None,
        model=model,
        usage=SimpleNamespace(input_tokens=inp, output_tokens=out),
        content=[SimpleNamespace(type="text", text=text)],
    )


def claude_tool_use(*calls, model="claude-haiku-5-5", inp=1500, out=100):
    """A turn that asks for tools: calls are (id, name, input) tuples."""
    blocks = [SimpleNamespace(type="text", text="Searching the library.")]
    blocks += [SimpleNamespace(type="tool_use", id=i, name=n, input=a) for i, n, a in calls]
    return SimpleNamespace(stop_reason="tool_use", stop_details=None, model=model,
                           usage=SimpleNamespace(input_tokens=inp, output_tokens=out), content=blocks)


class FakeChat:
    """Same surface litellm_client uses on LangChain's ChatOpenAI: bind(...).invoke(messages)."""

    def __init__(self, response=None, error=None):
        self.response, self.error, self.bound, self.messages = response, error, None, None

    def bind(self, **kwargs):
        self.bound = kwargs
        return self

    def invoke(self, messages):
        self.messages = messages
        if self.error:
            raise self.error
        return self.response


def chat_response(text, finish="stop", model="qwen3.5", headers=None):
    metadata = {"finish_reason": finish, "model_name": model}
    if headers is not None:
        metadata["headers"] = headers
    return SimpleNamespace(content=text, response_metadata=metadata,
                           usage_metadata={"input_tokens": 40, "output_tokens": 10})


class ByTagAnthropic:
    """A fake Claude client that answers by the tag its user message opens with (<question>, <case>,
    <review>, ...), so calls that run in parallel threads get the right answer whatever their order."""

    def __init__(self, **responses):
        self.responses, self.calls = responses, []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        text = kwargs["messages"][0]["content"]
        text = text if isinstance(text, str) else text[0]["text"]
        tag = text.lstrip().split(">", 1)[0].lstrip("<")
        return self.responses[tag]
