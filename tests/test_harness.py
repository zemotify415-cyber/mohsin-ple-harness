"""Mock tests for mohsin-ple-harness (no Docker, no API keys, no network).

Stubs the `openai` and `websockets` modules, fakes the task session, and
scripts model replies to prove the worker -> verifier -> fix -> done flow.

Run: python3 tests/test_harness.py
"""

import asyncio
import json
import os
import pathlib
import sys
import types

os.environ["MODEL_NAME"] = "claude-opus-5-5"
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))


# --- stub third-party modules before importing serve/taskbridge ----------
class _OpenAIError(Exception):
  pass


class _APIError(_OpenAIError):
  pass


class _APIStatusError(_APIError):
  status_code = 500


openai_stub = types.ModuleType("openai")
openai_stub.OpenAIError = _OpenAIError
openai_stub.APIError = _APIError
openai_stub.APIStatusError = _APIStatusError
openai_stub.AsyncOpenAI = lambda **kw: types.SimpleNamespace()
sys.modules["openai"] = openai_stub

ws_stub = types.ModuleType("websockets")
ws_asyncio = types.ModuleType("websockets.asyncio")
ws_server = types.ModuleType("websockets.asyncio.server")
ws_server.serve = lambda *a, **kw: None
ws_exc = types.ModuleType("websockets.exceptions")


class _ConnectionClosed(Exception):
  pass


ws_exc.ConnectionClosed = _ConnectionClosed
sys.modules.update({
    "websockets": ws_stub,
    "websockets.asyncio": ws_asyncio,
    "websockets.asyncio.server": ws_server,
    "websockets.exceptions": ws_exc,
})

import serve  # noqa: E402


# --- fake model client ----------------------------------------------------
def chunk(text="", tool=None, finish=None):
  delta = types.SimpleNamespace(
      content=text, reasoning_content=None, reasoning=None,
      tool_calls=None, model_extra={},
  )
  if tool:
    name, args = tool
    delta.tool_calls = [types.SimpleNamespace(
        index=0, id="call_1", model_extra={},
        function=types.SimpleNamespace(
            name=name, arguments=json.dumps(args), model_extra={}),
    )]
  choice = types.SimpleNamespace(delta=delta, finish_reason=finish)
  usage = types.SimpleNamespace(
      prompt_tokens=100, completion_tokens=10,
      prompt_tokens_details=types.SimpleNamespace(cached_tokens=0))
  return types.SimpleNamespace(choices=[choice], usage=usage)


class FakeClient:
  """Scripts replies per phase: queues of chunk-lists keyed by role."""

  def __init__(self, worker_replies, verifier_replies):
    self.queues = {"worker": list(worker_replies),
                   "verifier": list(verifier_replies)}
    self.calls = []
    self.chat = types.SimpleNamespace(
        completions=types.SimpleNamespace(create=self._create))

  async def _create(self, **kwargs):
    system = kwargs["messages"][0]["content"]
    if isinstance(system, list):
      system = system[0]["text"]
    role = "verifier" if "independent checking engineer" in system \
        else "worker"
    self.calls.append((role, kwargs))
    reply = self.queues[role].pop(0)
    if isinstance(reply, Exception):
      raise reply

    async def gen():
      for c in reply:
        yield c

    return gen()


class FakeSession:
  def __init__(self, instruction, budget=21600):
    self.instruction = instruction
    self.workdir = "/app"
    self.mcp_servers = []
    self.limits = {}
    self.final_message = ""
    self.budget = budget
    self.files = {}
    self.logs = []
    self.usages = []

  def time_left(self):
    return self.budget

  async def exec(self, command, timeout_sec=120):
    if "find ." in command:  # preflight
      return {"exit_code": 0, "output": "/app\ntotal 8\n123\t./inputs.csv"}
    if "test -e" in command:  # missing-path check
      missing = [p for p in ("output/report.pdf", "output/calc.xlsx")
                 if f"/app/{p}" not in self.files and p not in self.files]
      return {"exit_code": 0, "output": "\n".join(missing)}
    return {"exit_code": 0, "output": "ok"}

  async def write_file(self, path, content, append=False):
    self.files[path] = content
    return len(content.encode())

  async def read_file(self, path):
    return self.files[path].encode()

  async def log(self, text):
    self.logs.append(text)

  async def usage(self, *args):
    self.usages.append(args)


INSTRUCTION = ("Design the frame. Deliver output/report.pdf and "
               "output/calc.xlsx using inputs.csv.")


def text_reply(text):
  return [chunk(text=text, finish="stop")]


def tool_reply(name, args):
  return [chunk(tool=(name, args), finish="tool_calls")]


async def scenario_gaps_then_pass():
  session = FakeSession(INSTRUCTION)
  serve.client = FakeClient(
      worker_replies=[
          tool_reply("write_file", {"path": "output/report.pdf",
                                    "content": "draft"}),
          text_reply("Delivered output/report.pdf. Load 42 kN."),
          tool_reply("write_file", {"path": "output/calc.xlsx",
                                    "content": "calc"}),
          text_reply("Delivered output/report.pdf and output/calc.xlsx. "
                     "Load 42 kN."),
      ],
      verifier_replies=[
          text_reply("GAPS\n1. output/calc.xlsx is missing."),
          text_reply("PASS\nAll deliverables check out."),
      ],
  )
  summary = await serve.solve(session)
  assert "calc.xlsx" in summary, summary
  assert "/app/output/calc.xlsx" in session.files
  roles = [r for r, _ in serve.client.calls]
  assert roles == ["worker", "worker", "verifier",
                   "worker", "worker", "verifier"], roles
  # preflight inventory injected into first worker user message
  first_user = serve.client.calls[0][1]["messages"][1]["content"]
  if isinstance(first_user, list):  # Claude cache-marked content blocks
    first_user = first_user[0]["text"]
  assert "preflight inventory" in first_user and "inputs.csv" in first_user
  # efforts: worker max, verifier medium
  efforts = [(r, kw.get("reasoning_effort"))
             for r, kw in serve.client.calls]
  assert ("worker", "max") in efforts and ("verifier", "medium") in efforts
  # verifier offered read-only tools only
  vtools = [t["function"]["name"] for r, kw in serve.client.calls
            if r == "verifier" for t in kw["tools"]]
  assert "write_file" not in vtools and "edit_file" not in vtools, vtools
  assert "bash" in vtools and "read_file" in vtools
  # usage was reported
  assert session.usages, "no usage reported"
  print("PASS scenario_gaps_then_pass")


async def scenario_immediate_pass():
  session = FakeSession(INSTRUCTION)
  session.files = {"/app/output/report.pdf": "x",
                   "/app/output/calc.xlsx": "y"}
  serve.client = FakeClient(
      worker_replies=[text_reply("Done: both files, 42 kN.")],
      verifier_replies=[text_reply("PASS")],
  )
  summary = await serve.solve(session)
  assert summary.startswith("Done:"), summary
  assert [r for r, _ in serve.client.calls] == ["worker", "verifier"]
  print("PASS scenario_immediate_pass")


async def scenario_verifier_failure_fallback():
  session = FakeSession(INSTRUCTION)
  serve.client = FakeClient(
      worker_replies=[text_reply("Worker summary survives.")],
      verifier_replies=[RuntimeError("verifier exploded")],
  )
  summary = await serve.solve(session)
  assert summary == "Worker summary survives.", summary
  assert any("verify: failed" in log for log in session.logs)
  print("PASS scenario_verifier_failure_fallback")


async def scenario_short_task_skips_verify():
  session = FakeSession("Write /app/hello.txt", budget=300)
  serve.client = FakeClient(
      worker_replies=[text_reply("Wrote /app/hello.txt")],
      verifier_replies=[],
  )
  summary = await serve.solve(session)
  assert "hello.txt" in summary
  assert [r for r, _ in serve.client.calls] == ["worker"]
  print("PASS scenario_short_task_skips_verify")


def unit_checks():
  paths = serve.candidate_paths(INSTRUCTION)
  assert "output/report.pdf" in paths and "output/calc.xlsx" in paths
  assert "inputs.csv" in paths
  assert serve.candidate_paths("see https://example.com/a.pdf") == []
  assert serve.verdict_passed("PASS\nnotes")
  assert serve.verdict_passed("\n  pass")
  assert not serve.verdict_passed("GAPS\n1. missing")
  assert not serve.verdict_passed("")
  assert serve.readish_mcp("apps__get_document")
  assert serve.readish_mcp("cad__list_entities")
  assert not serve.readish_mcp("apps__create_document")
  assert not serve.readish_mcp("apps__get_and_update_cell")
  print("PASS unit_checks")


async def main():
  unit_checks()
  await scenario_gaps_then_pass()
  await scenario_immediate_pass()
  await scenario_verifier_failure_fallback()
  await scenario_short_task_skips_verify()
  print("ALL TESTS PASSED")


if __name__ == "__main__":
  asyncio.run(main())
