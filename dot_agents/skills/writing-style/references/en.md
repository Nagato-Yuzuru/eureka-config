# English Writing Guide

## Shared Rules

- **Direct engineering English**: Use short sentences, active voice, and natural engineering phrasing. Common technical idioms (`tightly coupled`, `bake into`, `untangle`, `down the road`) are welcome when they say the point cleanly.
- **Guardrails**:
  - Use periods and commas instead of em dashes or mid-sentence connector colons.
  - State the point directly instead of `"Not just X, but Y"` or forced groups of three.
  - Cut wordy filler (`in order to` -> `to`, `due to the fact that` -> `because`, `it is important to note that`).

## Casual

Peer-to-peer prose without stiff headings. Standard engineering shorthand (`LGTM`, `nit`, `IMO`, `FWIW`, `sgtm`, `PTAL`) and conversational idioms fit naturally as long as the technical point stays clear.

## Formal

Full words without chat shorthand, with explicit section headings when the change or document spans multiple parts. Complete context and verification steps, still direct and free of filler.

## Before -> After

- **Em dash & inflated framing -> Concrete mechanism**
  - Before: `This isn't just a timeout tweak — it significantly enhances webhook reliability across the board.`
  - After: `Increasing the timeout from 5s to 15s and adding an Idempotency-Key header prevents duplicate webhook deliveries.`
- **Generic wrap-up -> Stop on the last fact**
  - Before: `Tested locally with a mock server. Overall, this makes the pipeline much more resilient.`
  - After: `Tested locally against a slow mock server.`
