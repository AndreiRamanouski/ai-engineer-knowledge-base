#!/usr/bin/env python3
"""Smoke-test the Claude API behaviours this knowledge base documents, against the real API.

Each check is small and self-contained and names the page it backs. Run it after SDK or API version
upgrades, and every few months, to catch pages that have gone stale. It makes about 30 API calls
(a few cents to tens of cents with the default model); the batch check is opt-in because it can take minutes.

Usage:
    pip install "anthropic>=2.25" pydantic pillow     # pillow is optional (image check)
    export ANTHROPIC_API_KEY=sk-ant-...
    python3 scripts/smoke_test_api.py                  # asks before spending money
    python3 scripts/smoke_test_api.py --yes --only streaming,tool_use
    python3 scripts/smoke_test_api.py --yes --batch --report smoke.json
"""
import argparse
import asyncio
import base64
import io
import json
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field

import anthropic
from pydantic import BaseModel, Field

DEFAULT_MODEL = "claude-opus-5-6"
# Illustrative USD per million tokens, for the cost estimate only: check the pricing page.
PRICE_IN, PRICE_OUT = 5.00, 25.00


class Skip(Exception):
    """Raised by a check that can't run here (missing optional dependency, flag not set)."""


@dataclass
class Ctx:
    client: anthropic.Anthropic
    model: str
    run_batch: bool
    usages: list = field(default_factory=list)

    def track(self, response):
        if getattr(response, "usage", None) is not None:
            self.usages.append(response.usage)
        return response


@dataclass
class Check:
    name: str
    page: str
    fn: Callable[[Ctx], str]
    calls: int


CHECKS: list[Check] = []


def check(name: str, page: str, calls: int = 1):
    def register(fn: Callable[[Ctx], str]) -> Callable[[Ctx], str]:
        CHECKS.append(Check(name, page, fn, calls))
        return fn
    return register


def text_of(message) -> str:
    return "".join(b.text for b in message.content if b.type == "text")


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def user(content) -> list[dict]:
    return [{"role": "user", "content": content}]


# --- 3. LLM APIs & Integration ------------------------------------------------------------------

@check("basic_message", "3/API Fundamentals/What goes over the wire")
def basic_message(ctx: Ctx) -> str:
    raw = ctx.client.messages.with_raw_response.create(
        model=ctx.model, max_tokens=256, system="Answer in one short sentence.",
        messages=user("Offer A costs 180 EUR, offer B 197 EUR. Which is cheaper?"))
    msg = ctx.track(raw.parse())
    expect(msg.stop_reason == "end_turn", f"stop_reason={msg.stop_reason}")
    expect("A" in text_of(msg), f"unexpected answer: {text_of(msg)!r}")
    expect(bool(raw.request_id), "no request-id header")
    return f"request-id present; {msg.usage.input_tokens} in / {msg.usage.output_tokens} out"


@check("sampling_params_rejected", "1/How LLMs Work/Sampling and decoding parameters")
def sampling_params_rejected(ctx: Ctx) -> str:
    try:
        ctx.client.messages.create(model=ctx.model, max_tokens=16, messages=user("Hi"),
                                   extra_body={"temperature": 0})
    except anthropic.BadRequestError as e:
        return f"temperature rejected with 400 as documented ({e.message[:60]})"
    raise AssertionError("temperature was accepted: update the sampling page and API version notes")


@check("max_tokens_truncation", "1/How LLMs Work/Sampling and decoding parameters")
def max_tokens_truncation(ctx: Ctx) -> str:
    msg = ctx.track(ctx.client.messages.create(
        model=ctx.model, max_tokens=24, messages=user("List twenty European capital cities, one per line.")))
    expect(msg.stop_reason == "max_tokens", f"stop_reason={msg.stop_reason}")
    return "stop_reason=max_tokens"


@check("count_tokens_and_models", "3/API Fundamentals/What goes over the wire", calls=2)
def count_tokens_and_models(ctx: Ctx) -> str:
    n = ctx.client.messages.count_tokens(model=ctx.model, messages=user("Which offer is cheaper?")).input_tokens
    info = ctx.client.models.retrieve(ctx.model)
    expect(n > 0 and info.max_input_tokens and info.max_tokens, "missing token count or model limits")
    return f"{n} tokens; context {info.max_input_tokens:,}, max output {info.max_tokens:,}"


@check("conversation_history", "3/API Fundamentals/Conversations and content blocks", calls=2)
def conversation_history(ctx: Ctx) -> str:
    messages: list = user("Remember the campaign code WINTER-42. Reply with just OK.")
    first = ctx.track(ctx.client.messages.create(model=ctx.model, max_tokens=64, messages=messages))
    messages += [{"role": "assistant", "content": first.content},
                 {"role": "user", "content": "Which campaign code did I give you?"}]
    second = ctx.track(ctx.client.messages.create(model=ctx.model, max_tokens=64, messages=messages))
    expect("WINTER-42" in text_of(second), f"history not used: {text_of(second)!r}")
    return "full response.content accepted back in history"


@check("mid_conversation_system_message", "3/API Fundamentals/Conversations and content blocks")
def mid_conversation_system_message(ctx: Ctx) -> str:
    msg = ctx.track(ctx.client.messages.create(
        model=ctx.model, max_tokens=64,
        messages=[{"role": "user", "content": "Say hello."},
                  {"role": "system", "content": "Reply in German."}]))
    expect(msg.stop_reason == "end_turn", f"stop_reason={msg.stop_reason}")
    return f"accepted; reply: {text_of(msg)[:40]!r}"


@check("streaming", "3/API Fundamentals/Streaming")
def streaming(ctx: Ctx) -> str:
    deltas = 0
    with ctx.client.messages.stream(model=ctx.model, max_tokens=256,
                                    messages=user("Count from 1 to 10 in words.")) as stream:
        for _ in stream.text_stream:
            deltas += 1
        final = ctx.track(stream.get_final_message())
    expect(deltas > 1 and final.stop_reason == "end_turn", f"deltas={deltas}, stop_reason={final.stop_reason}")
    return f"{deltas} text deltas, final message assembled"


class Comparison(BaseModel):
    cheaper: str = Field(description='"A", "B" or "same"')
    difference_eur: float = Field(ge=0, description="Absolute price difference in EUR")


@check("structured_output_parse", "3/API Fundamentals/Structured outputs")
def structured_output_parse(ctx: Ctx) -> str:
    r = ctx.track(ctx.client.messages.parse(
        model=ctx.model, max_tokens=1024, output_format=Comparison,
        messages=user("Offer A: 240 EUR, 25% off, free shipping. Offer B: 260 EUR, 30% off, 15 EUR shipping.")))
    expect(r.stop_reason == "end_turn" and r.parsed_output is not None, f"stop_reason={r.stop_reason}")
    out = r.parsed_output
    expect(out.cheaper == "A" and abs(out.difference_eur - 17) < 0.01, f"wrong values: {out}")
    return f"parsed {out}"


@check("raw_schema_minimum_rejected", "3/API Fundamentals/Structured outputs")
def raw_schema_minimum_rejected(ctx: Ctx) -> str:
    schema = {"type": "object", "properties": {"pct": {"type": "integer", "minimum": 0}},
              "required": ["pct"], "additionalProperties": False}
    try:
        ctx.client.messages.create(model=ctx.model, max_tokens=64, messages=user("Give a discount percent."),
                                   output_config={"format": {"type": "json_schema", "schema": schema}})
    except anthropic.BadRequestError:
        return "numeric minimum rejected with 400 as documented"
    raise AssertionError("minimum was accepted in a raw schema: update the structured outputs pages")


@check("images", "3/API Fundamentals/Images, PDFs and audio")
def images(ctx: Ctx) -> str:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as e:
        raise Skip("pillow not installed") from e
    img = Image.new("RGB", (900, 300), "white")
    ImageDraw.Draw(img).text((40, 90), "SKI BOOTS -25%", fill="black", font=ImageFont.load_default(size=80))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    msg = ctx.track(ctx.client.messages.create(model=ctx.model, max_tokens=64, messages=user([
        {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                     "data": base64.standard_b64encode(buf.getvalue()).decode()}},
        {"type": "text", "text": "What discount percentage does this flyer show? Answer with the number only."}])))
    expect("25" in text_of(msg), f"answer: {text_of(msg)!r}")
    return f"read 25% from the image; {msg.usage.input_tokens} input tokens"


def tiny_pdf(lines: list[str]) -> bytes:
    """A valid one-page PDF with plain text lines, no dependencies."""
    text = "BT /F1 14 Tf 72 760 Td 18 TL " + " ".join(
        "(" + ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") '" for ln in lines) + " ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(text), text.encode("latin-1")),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


@check("pdf_with_citations", "3/API Fundamentals/Images, PDFs and audio")
def pdf_with_citations(ctx: Ctx) -> str:
    pdf = tiny_pdf(["Supplier contract 2027", "Notice period: 90 days.", "Late delivery penalty: 2% per week."])
    msg = ctx.track(ctx.client.messages.create(model=ctx.model, max_tokens=512, messages=user([
        {"type": "document", "title": "Supplier contract",
         "source": {"type": "base64", "media_type": "application/pdf", "data": base64.b64encode(pdf).decode()},
         "citations": {"enabled": True}},
        {"type": "text", "text": "What is the notice period?"}])))
    cited = any(getattr(b, "citations", None) for b in msg.content if b.type == "text")
    expect("90" in text_of(msg), f"answer: {text_of(msg)!r}")
    expect(cited, "no citations returned")
    return f"answer cites the PDF; {msg.usage.input_tokens} input tokens for one page"


# --- 5. Tools, Agents & MCP ---------------------------------------------------------------------

OFFER_TOOL = {
    "name": "get_offer",
    "description": "Get a CRM offer by ID, including its discount.",
    "strict": True,
    "input_schema": {"type": "object", "properties": {"offer_id": {"type": "string"}},
                     "required": ["offer_id"], "additionalProperties": False},
}


@check("tool_use", "5/Agent Fundamentals/Tool use and the agent loop", calls=2)
def tool_use(ctx: Ctx) -> str:
    messages: list = user("What discount does offer o1 have? Use the tool.")
    first = ctx.track(ctx.client.messages.create(model=ctx.model, max_tokens=1024, tools=[OFFER_TOOL],
                                                 messages=messages))
    calls = [b for b in first.content if b.type == "tool_use"]
    expect(first.stop_reason == "tool_use" and calls, f"no tool call (stop_reason={first.stop_reason})")
    expect(calls[0].input.get("offer_id") == "o1", f"arguments: {calls[0].input}")
    messages += [{"role": "assistant", "content": first.content},
                 {"role": "user", "content": [{"type": "tool_result", "tool_use_id": calls[0].id,
                                               "content": json.dumps({"id": "o1", "discount_pct": 25})}]}]
    final = ctx.track(ctx.client.messages.create(model=ctx.model, max_tokens=1024, tools=[OFFER_TOOL],
                                                 messages=messages))
    expect("25" in text_of(final), f"answer: {text_of(final)!r}")
    return "tool_use → tool_result → answer"


@check("code_execution", "5/Agent Fundamentals/Code execution and computer use")
def code_execution(ctx: Ctx) -> str:
    msg = ctx.track(ctx.client.messages.create(
        model=ctx.model, max_tokens=4096, tools=[{"type": "code_execution_20260521", "name": "code_execution"}],
        messages=user("Use code to compute 260*0.7 + 15 - 240*0.75 and report the result.")))
    ran = [b for b in msg.content if b.type.endswith("code_execution_tool_result")]
    expect(ran, f"no code execution result blocks: {[b.type for b in msg.content]}")
    expect("17" in text_of(msg), f"answer: {text_of(msg)!r}")
    return f"{len(ran)} execution result block(s); container {getattr(msg.container, 'id', None)}"


@check("memory_tool", "5/Agent Fundamentals/Context engineering and memory", calls=3)
def memory_tool(ctx: Ctx) -> str:
    from anthropic.lib.tools import BetaAbstractMemoryTool

    store: dict[str, str] = {}

    class DictMemory(BetaAbstractMemoryTool):
        def view(self, command):
            return store.get(command.path) or "\n".join(p for p in store if p.startswith(command.path)) or "empty"

        def create(self, command):
            store[command.path] = command.file_text
            return "saved"

        def str_replace(self, command):
            store[command.path] = store[command.path].replace(command.old_str, command.new_str)
            return "updated"

        def insert(self, command):
            store[command.path] = store.get(command.path, "") + "\n" + command.insert_text
            return "updated"

        def delete(self, command):
            store.pop(command.path, None)
            return "deleted"

        def rename(self, command):
            store[command.new_path] = store.pop(command.old_path)
            return "renamed"

    runner = ctx.client.beta.messages.tool_runner(
        model=ctx.model, max_tokens=4096, tools=[DictMemory()],
        messages=user("Save to memory that I prefer weekly reports on Mondays, then confirm briefly."))
    for message in runner:
        ctx.track(message)
    expect(any("monday" in v.lower() for v in store.values()), f"nothing saved: {store}")
    return f"memory files written: {sorted(store)}"


@check("context_management_betas", "5/Agent Fundamentals/Context engineering and memory", calls=2)
def context_management_betas(ctx: Ctx) -> str:
    for beta, edit in (("context-management-2025-06-27", "clear_tool_uses_20250919"),
                       ("compact-2026-01-12", "compact_20260112")):
        msg = ctx.track(ctx.client.beta.messages.create(
            model=ctx.model, max_tokens=64, betas=[beta], context_management={"edits": [{"type": edit}]},
            messages=user("Say OK.")))
        expect(msg.stop_reason == "end_turn", f"{edit}: stop_reason={msg.stop_reason}")
    return "context editing and compaction requests accepted"


# --- 8. LLMOps & Production ---------------------------------------------------------------------

@check("prompt_caching", "8/Cost/Prompt and response caching", calls=2)
def prompt_caching(ctx: Ctx) -> str:
    rules = "\n".join(f"Rule {i}: offers in category {i % 7} need approval above {10 + i % 30}% discount."
                      for i in range(120))                      # comfortably above the minimum cacheable length
    system = [{"type": "text", "text": "You check offers against these rules.\n" + rules,
               "cache_control": {"type": "ephemeral"}}]
    a = ctx.track(ctx.client.messages.create(model=ctx.model, max_tokens=32, system=system,
                                             messages=user("Rule 5: what's the threshold?")))
    b = ctx.track(ctx.client.messages.create(model=ctx.model, max_tokens=32, system=system,
                                             messages=user("Rule 9: what's the threshold?")))
    expect(b.usage.cache_read_input_tokens > 0,
           f"no cache read (write={a.usage.cache_creation_input_tokens}, read={b.usage.cache_read_input_tokens})")
    return f"wrote {a.usage.cache_creation_input_tokens}, then read {b.usage.cache_read_input_tokens} cached tokens"


@check("errors_typed", "8/Reliability/Timeouts, retries and fallbacks")
def errors_typed(ctx: Ctx) -> str:
    try:
        ctx.client.with_options(max_retries=0).messages.create(
            model="claude-model-that-does-not-exist", max_tokens=8, messages=user("Hi"))
    except anthropic.NotFoundError as e:
        expect(bool(e.request_id), "no request id on error")
        return "NotFoundError with request id"
    raise AssertionError("unknown model did not raise NotFoundError")


@check("server_side_fallback", "8/Reliability/Timeouts, retries and fallbacks")
def server_side_fallback(ctx: Ctx) -> str:
    msg = ctx.track(ctx.client.beta.messages.create(
        model=ctx.model, max_tokens=32, betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        messages=user("Say OK.")))
    expect(msg.stop_reason == "end_turn", f"stop_reason={msg.stop_reason}")
    return f"accepted; served by {msg.model}"


@check("async_concurrency", "2/Python Basics/Async Python", calls=3)
def async_concurrency(ctx: Ctx) -> str:
    async def run() -> list:
        slots = asyncio.Semaphore(3)
        async with anthropic.AsyncAnthropic() as client:
            async def one(i: int):
                async with slots:
                    return await client.messages.create(model=ctx.model, max_tokens=16,
                                                        messages=user(f"Reply with the number {i}."))
            return await asyncio.gather(*(one(i) for i in range(3)))

    start = time.perf_counter()
    results = asyncio.run(run())
    for r in results:
        ctx.track(r)
    expect(all(r.stop_reason == "end_turn" for r in results), "a concurrent call failed")
    return f"3 concurrent calls in {time.perf_counter() - start:.1f}s"


@check("batch", "8/Cost/Batch processing", calls=4)
def batch(ctx: Ctx) -> str:
    if not ctx.run_batch:
        raise Skip("pass --batch to run (can take minutes)")
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request

    b = ctx.client.messages.batches.create(requests=[
        Request(custom_id=f"o{i}", params=MessageCreateParamsNonStreaming(
            model=ctx.model, max_tokens=32, messages=user(f"Reply with the word offer{i}.")))
        for i in range(2)])
    deadline = time.time() + 30 * 60
    while (b := ctx.client.messages.batches.retrieve(b.id)).processing_status != "ended":
        expect(time.time() < deadline, "batch not finished after 30 minutes")
        time.sleep(20)
    results = {r.custom_id: r.result for r in ctx.client.messages.batches.results(b.id)}
    for r in results.values():
        if r.type == "succeeded":
            ctx.track(r.message)
    expect(sorted(results) == ["o0", "o1"] and all(r.type == "succeeded" for r in results.values()),
           f"results: { {k: v.type for k, v in results.items()} }")
    return "2 results matched by custom_id"


# --- runner -------------------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--only", help="comma-separated check names")
    parser.add_argument("--batch", action="store_true", help="also run the batch check (slow)")
    parser.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    parser.add_argument("--report", help="write results as JSON to this file")
    args = parser.parse_args()

    selected = [c for c in CHECKS if not args.only or c.name in args.only.split(",")]
    if not selected:
        print("No checks selected. Available:", ", ".join(c.name for c in CHECKS))
        return 2
    calls = sum(c.calls for c in selected if c.name != "batch" or args.batch)
    print(f"{len(selected)} checks against {args.model}: about {calls} API calls, a few cents to tens of cents.")
    if not args.yes and input("Continue? [y/N] ").strip().lower() != "y":
        return 1

    ctx = Ctx(client=anthropic.Anthropic(), model=args.model, run_batch=args.batch)
    rows = []
    for c in selected:
        ctx.usages = []
        start = time.perf_counter()
        try:
            note, status = c.fn(ctx), "PASS"
        except Skip as e:
            note, status = str(e), "SKIP"
        except Exception as e:                       # a failing check must not stop the others
            note, status = f"{type(e).__name__}: {e}"[:300], "FAIL"
            if not isinstance(e, AssertionError):
                traceback.print_exc(limit=2)
        tokens_in = sum(u.input_tokens + (u.cache_creation_input_tokens or 0) + (u.cache_read_input_tokens or 0)
                        for u in ctx.usages)
        tokens_out = sum(u.output_tokens for u in ctx.usages)
        cost = (tokens_in * PRICE_IN + tokens_out * PRICE_OUT) / 1e6
        rows.append({"check": c.name, "status": status, "page": c.page, "note": note,
                     "seconds": round(time.perf_counter() - start, 1), "input_tokens": tokens_in,
                     "output_tokens": tokens_out, "est_cost_usd": round(cost, 4)})
        print(f"{status:4}  {c.name:32} {rows[-1]['seconds']:5.1f}s  ~${cost:.4f}  {note}")

    failed = [r for r in rows if r["status"] == "FAIL"]
    total = sum(r["est_cost_usd"] for r in rows)
    print(f"\n{len(rows) - len(failed)}/{len(rows)} passed or skipped; estimated cost ${total:.2f} "
          f"(at illustrative prices of ${PRICE_IN}/{PRICE_OUT} per M tokens, without cache discounts)")
    for r in failed:
        print(f"  revisit: {r['page']}  ({r['check']})")
    if args.report:
        with open(args.report, "w") as f:
            json.dump({"model": args.model, "anthropic_sdk": anthropic.__version__, "results": rows}, f, indent=2)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
