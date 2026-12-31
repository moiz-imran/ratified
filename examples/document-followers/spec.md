# Spec: document-followers

## Target behaviour

| Action | Notifications | Followers |
|---|---|---|
| Edit that changes the text | One per follower | Unchanged |
| Edit that changes only the format | None (D2) | Unchanged |
| Move to another folder | None (D1) | Unchanged |
| Copy | None | The copy has none. The original keeps its own. |

## Contracts

- `Document`, `Notification` and the four function signatures do not change.
- `Store.save` still writes a document and its notifications together.

## Examples

- E1: ana and ben follow d1, the text changes -> one notification each. Ticket: "When a document changes, notify each follower once." Exempt: a single edit already does this, and it must stay the same
- E2: ana follows d1, the same text edit is sent twice -> one notification. Ticket: "When a document changes, notify each follower once."
- E3: ana follows d1, only the format changes -> no notification. Ask 2
- E4: ana and ben follow d1, it moves to f2 -> it is in f2 and both still follow it. Ticket: "Moving a document must not lose its followers."
- E5: ana follows d1, it is copied to d2 -> d2 has no followers and ana still follows d1. Ticket: "A copy is a new document. It starts with no followers, and the original keeps its own."

## How the new steps combine with existing steps

| New step | Existing step | What settles it |
|---|---|---|
| Keep followers on a move | A move creates the document again with `newDocument` | "Moving a document must not lose its followers." |
| Start a copy with no followers | A copy clones every field | "A copy is a new document. It starts with no followers, and the original keeps its own." |
| Notify on a change | A move saves the document | No quote. Ask 1, answered in D1. |
| Notify on a change | An edit saves text and format together | No quote. Ask 2, answered in D2. |

## Errors, retries and replays

- An unknown document id still throws, and nothing is saved.
- The same text edit sent twice notifies once, because the second one changes no text.

## Questions for the user (answered in `decisions.md`)

- Ask 1: Does a move notify followers? Recommend no.
- Ask 2: Does a formatting-only edit notify followers? Recommend no.

One slice: four files, one layer.
