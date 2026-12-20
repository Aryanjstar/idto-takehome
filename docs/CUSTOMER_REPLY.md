Subject: Re: Ticket #5823 — registry check failures and charges

Hello,

Thank you for the detailed report, and sorry for the disruption to your
overnight batches. This was not nightly maintenance, and you do not need
to move your batch.

We found the causes on our side. Checks for LLP businesses were failing
in our service, and our billing incorrectly charged for some failed
checks. Your client's retries then repeated those charges, which is how
18 businesses produced 44 charged checks on Friday.

We have fixed the LLP handling, stopped charging for failed checks, and
made retries safe: repeating a submission now returns the original result
without a second charge. We are refunding the incorrect charges from
Thursday and Friday night.

Please keep sending a unique submission id per business and retrying as
you do today; that is now safe. If a check still fails after retries,
send us the submission id and we will trace it.

Regards,
Registry Check API team
