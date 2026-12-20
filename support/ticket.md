# Ticket #5823: Registry check API down every night

**From:** Platform engineer, Sorrel Capital (org id `org_sorrel`), platform@sorrel-capital.example
**Received:** Saturday 28 Nov 2026, 11:40
**Priority:** Urgent

Hello,

Your registry check API goes down at night. We validate new business borrowers in an overnight batch, and on both Thursday and Friday night a large part of the batch failed with server errors. We only call you from that batch, so we cannot say how you behave during the day. Our accounts team also says Friday night's batch shows 44 charged checks on your dashboard, but the batch only had 18 businesses in it.

Please fix your servers, or tell us when your nightly maintenance runs so we can move our batch to a time when you are up.

Nothing changed on our side. Our batch client is standard: when a call fails it retries up to 4 more times, one second apart.

Two examples from Friday night:

- `submission_id` SRL-7430, QUORVIN TEXTILES LLP, registration number 33DNBR2017LL219, director TANVI MARKANDE
- `submission_id` SRL-7442, QUORVIN TEXTILES LLP, registration number 27HTHR2020LL128, director RHEA DASTOOR

We need this fixed before tonight's batch, and we do not expect to pay for checks that failed.

Regards,
Platform engineer, Sorrel Capital
