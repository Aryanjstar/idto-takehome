# AI use log

I pair-built this with an AI assistant (Muse), as the brief expects, and
reviewed each part before moving on. The prompts that mattered most:

1. "Plan the whole assignment end to end first, then write code part by
   part, test and commit after each part." — set the order: wrapper,
   regression tests against the original, fix, reliability, docs.
2. "Analyse service.log quantitatively: charges, failures, retries,
   timeline — reconcile 44 charged vs 18 businesses." — produced the
   counts in the RCA instead of eyeballing the log.
3. "Retry policy must not bill either side twice; the upstream bills
   DONE and throttled requests and only stores the dedupe key once the
   answer is delivered." — forced the no-retry-on-timeout/throttle call.
4. "Regression tests must fail on the original on behaviour assertions;
   capture the before run before fixing anything."
5. "Never log a full registration number, director name or raw upstream
   body; customer reply under 200 words and never name the provider."

Where the AI was wrong or risky, and how it was caught:
- The first wrapper draft ran blocking provider calls inside an async
  handler, which would stall the event loop and break in-flight
  duplicate handling under real concurrency. Caught by thinking through
  the in-flight test; fixed by running the sync core in a threadpool.
- An early retry sketch retried throttled requests after Retry-After.
  Re-reading the provider billing rules showed throttled requests are
  billed upstream, so that retry could double-bill us. Changed to
  return 429 and let the customer's idempotent retry handle it.
- Test runs initially failed in my shell because of proxy environment
  variables confusing httpx; that was my environment, not the code, and
  unsetting them for the test command fixed it without code changes.

What I did not delegate: the root-cause judgement in the RCA (the AI
counted; I decided which defects were causes vs symptoms), the refund
recommendation, the dedupe-key scoping decision, and the final read of
every file before committing. I can explain and change each part live.
