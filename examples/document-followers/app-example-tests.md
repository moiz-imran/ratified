# Example tests: app (document-followers)

- E1: test/documents.test.ts > a text edit notifies each follower once
- E2: test/documents.test.ts > the same text edit sent twice notifies once
- E3: test/documents.test.ts > a formatting-only edit notifies nobody
- E4: test/documents.test.ts > a move keeps the followers and notifies nobody
- E5: test/documents.test.ts > a copy starts with no followers and the original keeps its own
