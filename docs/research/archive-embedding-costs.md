# Do optional archive embeddings count against a scan budget?

**Yes, sometimes.** With default metered pricing, a successful LiteLLM embedding can change the scan total that Strix compares with `--max-budget`. The embedding itself runs outside the scan budget checks. **Finishing the scan leaves the cost callback and report attached.** A later save in the same process can put an operator's embedding cost in a completed run. A standalone process with no report leaves scan totals unchanged, even if a scan runs in another process.

This answers [How does Strix account for optional archive embedding costs?](https://github.com/godgav/strix/issues/14) at [Strix cf6205d9](https://github.com/godgav/strix/tree/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65). The [backend decision](https://github.com/godgav/strix/issues/11#issuecomment-7909386991) puts optional embeddings in Strix. [Review timing](https://github.com/godgav/strix/issues/12#issuecomment-7910115112) allows review only after completion, so the active case tests accidental overlap. The [archive CLI](https://github.com/godgav/strix/issues/13#issuecomment-7910429948) is a design at this revision. The probes below simulate its embedding calls. The [LanceDB spike](https://github.com/godgav/strix/issues/8#issuecomment-7440430879) used local vectors and gives no billing evidence.

## What the probes measured

Each process embedded one synthetic summary or query. The mock returned 1,000 prompt tokens and 1,000 total tokens. Both inputs produced the same results. The bundled rate for `openai/text-embedding-3-small` yields **$0.000020** per response in this fixture. This is a local estimate. No money was spent.

| Where the call ran | Strix callbacks per call | Returned cost | Scan spend and budget |
| --- | ---: | ---: | --- |
| Active report, async ingest or search, or sync embedding | 1 | $0.000020 | Live $0 → $0.000020. Disk stayed at $0 until saved. Both hook checks detected the $0.000010 limit. |
| Completed report still bound, async ingest or search | 1 | $0.000020 | Same live change. Cleanup wrote $0.000020 to `run.json` with status still `completed`. No running budget check. |
| Fresh standalone async ingest or search, no scan setup | 0 | $0.000020 | No report, scan spend or budget check. The caller still gets usage and cost metadata. |
| SDK defaults configured, no report, async ingest | 1 | $0.000020 | The callback discarded the amount. No budget check. |
| BM25 alone with an active report | 0 | No request | Live and saved $0. Both checks passed. |

The active fixture used the actual hooks with no extra SDK usage. After delivery, the next `pause` start raised `BudgetPausedError` and the noninteractive `stop` end raised `BudgetExceededError`. The embedding had already returned. In the initially empty reports, saving showed `llm_usage.cost` and `observed_cost` equal to the estimate, with zero SDK requests, zero SDK tokens and no agents.

## How spend reaches a scan

1. **Registration and ownership are separate.** [Preflight](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/interface/main.py#L398-L418) can [initialize SDK defaults](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/interface/main.py#L111-L124) before the [CLI](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/interface/cli.py#L154-L167) or [TUI](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/interface/tui/runtime.py#L125-L129) binds a [process-global report](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/report/state.py#L186-L194). The [runner](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/core/runner.py#L345-L346) configures defaults again. [Subscription setup returns early](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/config/models.py#L733-L754). Otherwise [compatibility setup](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/config/models.py#L841-L854) [adds the function once to each available list](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/config/models.py#L1028-L1039), `success_callback` and `_async_success_callback`.
2. **Delivery selects the report.** [The callback](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/report/state.py#L1090-L1140) looks up the global when it runs. It ignores the call type, archive metadata, originating run, completion status and duplicate IDs. It [adds dollars only](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/report/state.py#L642-L660). SDK usage separately updates counts and saves. [Live spend and the last snapshot](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/report/state.py#L691-L715) can therefore differ.
3. **The limit belongs to the scan.** The [CLI option](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/interface/cli_args.py#L297-L308) passes through the [CLI](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/interface/cli.py#L257-L265) or [TUI](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/interface/tui/runtime.py#L236-L248) to the [runner hooks](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/core/runner.py#L523-L533). Under [stop](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/core/hooks.py#L413-L466), the SDK end hook checks live spend, pausing interactive runs or stopping headless ones. Headless children also have a reserve threshold. Under [pause](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/core/hooks.py#L225-L275), the check precedes the next SDK call. An asynchronous delivery may miss a check. Direct archive calls bypass both hooks.
4. **Completion saves a snapshot.** [Marking completion](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/report/state.py#L717-L739), [runner teardown](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/core/runner.py#L828-L848) and [cleanup](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/report/state.py#L791-L809) leave the global in place. [Main cleanup](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/interface/main.py#L525-L539) or the headless exit handler can save again. A late callback can affect whichever report is bound, even a new run. Only changes captured by a save carry through [hydration](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/report/usage.py#L241-L252) into [resume checks](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/core/runner.py#L420-L436). Process exit ends this in-memory association.

### Why the amount can be misleading

The [ledger](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/report/usage.py#L100-L115) prefers the [sum of observations over SDK estimates](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/report/usage.py#L144-L220) with default pricing. In a fresh report seeded with one estimated GPT-4o mini request, the first embedding observation **lowered** the total from $0.000150 to $0.000020. The existing agent received the entire $0.000020 attribution while its estimate stayed $0.000150. With previous observations, another positive value adds to their sum. Manually configured rates use per-agent costs instead, with an observed share possible for otherwise unpriced agents. [Subscription reports](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/report/state.py#L221-L236) suppress recorded cost.

[Strix takes the first positive value](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/report/state.py#L1090-L1173) from callback `response_cost`, hidden `response_cost`, hidden header `llm_provider-x-litellm-response-cost`, usage cost (including BYOK upstream charges where applicable), or recovered OpenRouter stream cost. Finally it tries a [usage-based price lookup](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/strix/report/state.py#L1175-L1238). The stream recovery path is specific to streamed responses. An “observed” amount can itself be an estimate.

| Active async fixture | Callback and hidden cost | Live USD | What reached Strix |
| --- | ---: | ---: | --- |
| Known model, tokens only | 0.000020 | 0.000020 | Local price × 1,000 |
| Mock `x-litellm-response-cost: 0.004`, known or unknown model | 0.004 | 0.004 | Header amount counted once |
| Same header set to zero, known model | 0 | 0.000020 | Strix skipped zero and estimated |
| Extra `usage.cost = 0.003`, known model | 0.000020 | 0.000020 | This adapter preserved counts and dropped the extra field |
| Unknown model, with or without that extra field | None | 0 | Callback fired once, tokens available, `observed_cost` remained null, checks passed |

### Why two registrations yielded one observation

Both [LiteLLM entry points](https://docs.litellm.ai/docs/embedding/supported_embedding) delivered one callback per tested request after configuring defaults twice. When `aembedding` delegates to `embedding`, the inner wrapper skips its own success logging. The async wrapper queues logging and the sync callable path filters out async requests. The async logger attempts to await the synchronous function. Its side effect occurs before awaiting the returned `None` raises a caught exception. This behavior depends on the pinned version. Replaying the same call ID and amount manually increased live spend from $0.000020 to $0.000040. That second invocation was injected by the probe.

Source references below are relative to the installed `litellm/` in the [locked wheel](https://github.com/godgav/strix/blob/cf6205d9b7986eec7b5a99e5fbd74aca338dfa65/uv.lock#L1127-L1154). They explain the observations for this adapter.

- Dispatch and delivery are in `main.py:5969–6019`, `utils.py:1189–1218,1625–1668`, `litellm_core_utils/litellm_logging.py:1816–1829,2829–2841,3035–3039,3152–3175` and `integrations/custom_logger.py:537–561`.
- The OpenAI path and usage conversion are in `llms/openai/openai.py:1232–1277` and `litellm_core_utils/llm_response_utils/convert_dict_to_response.py:754–787`. Hidden metadata and pricing are in `litellm_core_utils/llm_response_utils/response_metadata.py:66–86`, `cost_calculator.py:1778–1880` and `model_prices_and_context_window_backup.json:42395–42404` (USD 2 × 10⁻⁸ per input token).

## Recommendation for operator review

Keep optional embedding spend separate from scan totals across review now, later ingest and semantic search. Give the Strix embedding service sole responsibility for recording each billable request. Keep the adapter unaware of pricing. Route archive calls away from the scan callback before it mutates a report. Both tested paths exposed `call_type`, the same `litellm_call_id` as the response, and the synthetic `litellm_params.metadata.archive` flag. Test routing on every supported provider, including late delivery. Avoid temporarily removing global callbacks while other work runs.

Use one amount per charge, with its source and token count. Deduplicate repeated delivery by a stable request or attempt ID. Never add callback, response, header and token estimates together. Distinguish reported zero, estimate and unknown. Preserve separately billed retries and any incurred embedding spend if search falls back visibly to BM25. Keep summary and query text out of cost records.

**Operator decisions remain open.**

- Should archive work always have a separate allowance, or should any operation consume scan budget? If separate, what scope and limit apply to review, backfill and unattended search?
- Which credentials and prices apply, especially for subscription scans? Should an unknown price require confirmation, trigger keyword fallback for search, or permit a clearly labeled unpriced request?
- Where should estimates, actual charges and unknowns appear in terminal and JSON output? Should any totals persist, and for how long?

## Reproduce offline after dependency installation

Tested on macOS arm64 with uv 0.11.26, CPython 3.14.7, Strix 1.8.0, LiteLLM 1.101.0, OpenAI 2.53.0, Agents SDK 0.19.0 and HTTPX 0.28.1. From the repository root at this research revision, run `uv sync --locked`. The three existing test modules below passed (48 tests, two Pydantic warnings).

<details>
<summary>Run the synthetic probes and focused tests in a POSIX shell</summary>

```sh
set -eu
work=$(mktemp -d)
cat > "$work/probe.py" <<'PY'
import asyncio, json, math, socket, sys, tempfile, threading
from pathlib import Path
from types import SimpleNamespace as Obj

def offline(*args, **kwargs):
    raise AssertionError("network disabled")

socket.socket.connect = socket.create_connection = offline
import httpx, litellm, openai
from agents.usage import Usage
from litellm.litellm_core_utils.logging_worker import GLOBAL_LOGGING_WORKER
from strix.config.loader import load_settings
from strix.config.models import configure_sdk_model_defaults
from strix.core.hooks import BudgetExceededError, BudgetPausedError, ReportUsageHooks
from strix.report import state

mode, case = sys.argv[1:]
hits, calls = [], []
delivered = threading.Event()
original = state.litellm_cost_callback

def observe(k, r, *args):
    original(k, r, *args)
    calls.append((k["call_type"], k.get("response_cost"), k.get("litellm_call_id"),
                  k["litellm_params"]["metadata"].get("archive")))
    delivered.set()

state.litellm_cost_callback = observe
model = "unknown-probe" if case.startswith("unknown") else "text-embedding-3-small"

def reply(req):
    hits.append(req.url.path)
    usage = dict(prompt_tokens=1000, total_tokens=1000)
    if case.endswith("usage"):
        usage["cost"] = 0.003
    headers = {"x-litellm-response-cost": "0.004"} if case.endswith("header") else {}
    if case == "zero":
        headers["x-litellm-response-cost"] = "0"
    return httpx.Response(200, headers=headers, json=dict(model=model, object="list",
        data=[dict(index=0, object="embedding", embedding=[0.1, 0.2])], usage=usage))

async def operation():
    if case == "bm25":
        # One term present in one of two equal-length documents, k1 = 1.2.
        def score(doc):
            tf = doc.split().count("blue")
            return math.log(2) * tf * 2.2 / (tf + 1.2)
        assert max(["red", "blue"], key=score) == "blue"
        return
    opts = dict(api_key="mock", base_url="https://mock.invalid/v1", max_retries=0)
    kw = dict(model="openai/" + model, api_key="mock", metadata={"archive": True},
              input=["blue" if case == "search" else "synthetic blue summary"])
    transport = httpx.MockTransport(reply)
    if case == "sync":
        with openai.OpenAI(**opts, http_client=httpx.Client(transport=transport)) as c:
            r = litellm.embedding(**kw, client=c)
    else:
        async with openai.AsyncOpenAI(**opts, http_client=httpx.AsyncClient(transport=transport)) as c:
            r = await litellm.aembedding(**kw, client=c)
        await GLOBAL_LOGGING_WORKER.flush()
    if mode != "fresh":
        assert await asyncio.to_thread(delivered.wait, 5)
    print(r.usage, r._hidden_params.get("response_cost"), r._hidden_params.get("litellm_call_id"))

async def check(policy):
    hook = ReportUsageHooks(model="mock", max_budget_usd=0.00001, budget_policy=policy)
    ctx = Obj(context={})
    try:
        if policy == "pause":
            await hook.on_llm_start(ctx, None, None, [])
        else:
            await hook.on_llm_end(ctx, None, Obj(usage=None))
        print(policy, "pass")
    except (BudgetPausedError, BudgetExceededError) as exc:
        print(policy, type(exc).__name__)

async def main():
    assert state.get_global_report_state() is None
    if mode != "fresh":
        configure_sdk_model_defaults(load_settings())
        configure_sdk_model_defaults(load_settings())
    if mode in ("active", "done"):
        report = state.ReportState("synthetic")
        report._run_dir = Path(tempfile.mkdtemp())
        state.set_global_report_state(report)
        if case == "seed":
            report.record_sdk_usage(agent_id="a", model="openai/gpt-4o-mini",
                usage=Usage(requests=1, input_tokens=1000, total_tokens=1000))
        report.save_run_data(mark_complete=mode == "done")
        print("initial", report.get_total_llm_cost())
    await operation()
    print(mode, case, hits, calls)
    if mode in ("active", "done"):
        def saved():
            return json.loads((report._run_dir / "run.json").read_text())
        print("live", report.get_total_llm_cost(), "disk", saved()["llm_usage"]["cost"])
        if mode == "active":
            await check("pause")
            await check("stop")
        report.cleanup()
        print(saved()["status"], saved()["llm_usage"])
        if case == "replay":
            original(dict(response_cost=calls[0][1], litellm_call_id=calls[0][2]), {})
            print("after manual replay", report.get_total_llm_cost())

asyncio.run(main())
PY
probe_python() {
    env -i HOME="$work" PATH="$PATH" LITELLM_LOCAL_MODEL_COST_MAP=True \
        STRIX_LLM=openai/gpt-4o-mini .venv/bin/python "$@"
}
for mode in fresh active done; do
    for op in ingest search; do
        probe_python "$work/probe.py" "$mode" "$op"
    done
done
probe_python "$work/probe.py" setup ingest
for variant in sync bm25 header zero usage unknown unknown-usage unknown-header seed replay; do
    probe_python "$work/probe.py" active "$variant"
done
probe_python -m pytest -q tests/test_cost_tracking.py tests/test_cost_breakdown.py tests/test_pricing.py
```

</details>

Each probe starts a fresh interpreter. It blocks socket connections, injects a mock HTTP transport, uses the bundled cost map and calls the real Strix callback through a synchronous observer. It waits for logging before comparing live and saved values. Run files use temporary directories. The BM25 control scores two synthetic documents locally. Neither this control nor the embedding probes run the archive CLI, LanceDB or a scan. The fixtures cover accounting only. Retrieval quality, provider invoices, other callback schedules, cache hits, failures, retries and concurrent use remain untested. All dollar values are synthetic or derived from the bundled map.
