# Stuck log

1. **Why 44 charges for 18 businesses?** I first assumed the customer's
   retries alone explained it, but 18 businesses with retries could
   produce many counts. I scripted the log instead of reading it:
   grouped by (org, submission_id), response code and charge events.
   That showed Friday exactly: 9 successes + 30 charged 500s + 5 charged
   502s = 44, and separated the uncharged outage 502s. Next time I would
   script first, read second.

2. **Why did only some LLP checks fail?** One ticket example was an LLP
   that 500'd; the other was an LLP that 502'd. Comparing their log
   lines showed different upstream answers: snake_case entity (crash in
   our parsing) vs 503 HTML (never reached parsing). That split the
   incident into two causes instead of one "night outage".

3. **Safe retries.** My first instinct was retry everything with
   backoff. The provider docs made that unsafe: throttled requests are
   billed, and the dedupe key is only stored once an answer is
   delivered, so a timeout retry can double-bill. I worked through each
   outcome (DONE / throttled / timeout / 5xx / unusable) and only kept
   retries where neither side can be billed twice, reusing one dedupe
   key. The circuit-breaker threshold was the remaining judgement call:
   high enough not to mask ordinary failures in tests, low enough to
   fail fast in a real outage.
