# 0003. Dates, duplicates and threads checked, not trusted

- Status: Accepted
- Date: 2026-12-11

## Context

Headers in old mail are often wrong or damaged: clocks set to the wrong year, two-digit years written as "100",
messages without a Date, headers cut short when a copy failed, two different messages carrying the same Message-ID,
mailing lists whose References point to unrelated mail. Mail programs believe these fields, which is how unrelated
messages end up in one thread and how a duplicate filter based on Message-ID hides a different message.

## Decision

Dates. The Date header is compared with the first Received header (the bottom-most, written by the sender's server).
If they differ by more than 48 hours, or the Date is missing, unreadable or impossible, the Received date is used and
the message is flagged (`date_vs_received`, `missing_date`, `y2k_year`, `future`...). Without either, the date the
mail program stored with the copy is used. A message dated after the newest file that holds it is flagged
`after_source`. Every flag is kept, so doubtful dates can be shown as such.

Duplicates. A message is identified by a hash of its content: sender, sorted recipients, subject, Date, Message-ID,
decoded text and attachment hashes. Copies that differ only in what mail programs add when saving (status headers,
line endings, `>From ` quoting) share a `copy_hash`. A copy with damaged headers is merged into the best message with
the same text when none of the fields both have contradicts the other; the merged one is hidden, not deleted.
Message-IDs are never used to decide that two messages are the same.

Threads. In-Reply-To and References are followed only to a message that exists, and only if the answer is not older
than that message (beyond the tolerance), not more than 365 days later, and either the subjects match or the person
answering was in the first message (or the other way round): sharing the archive's owner proves nothing. When a
Message-ID is carried by several messages, the link goes to the only one that fits. Refused links are recorded with
the reason.

## Consequences

- Fewer threads than a mail program shows, but the ones shown are defensible, and every refusal can be inspected.
- The analysis runs on the database alone after every import and can be re-run (`bitacora analyze`) when the rules
  change.
- The rules are tested with synthetic mail carrying each trap (`tests/mailgen.py`).
