# Template check on 200 random lines

FR2 asks for 200 random lines to be checked by hand against their templates. I read each line next to its template and checked that the fixed words are kept, that the parts that change (block ID, IP, number, path) are masked, and that both describe the same event.

All 200 were correct, and all 200 also agree with Loghub's own templates.

| Template | Loghub event | Lines |
|---|---|---|
| `PacketResponder <NUM> for block <BLK> terminating` | E11 | 38 |
| `Received block <BLK> of size <NUM> from <IP>` | E9 | 34 |
| `BLOCK* NameSystem.addStoredBlock: blockMap updated: <IP> is added to <BLK> size <NUM>` | E26 | 33 |
| `Receiving block <BLK> src: <IP> dest: <IP>` | E5 | 29 |
| `BLOCK* NameSystem.delete: <BLK> is added to invalidSet of <IP>` | E23 | 25 |
| `Deleting block <BLK> file <PATH>` | E21 | 17 |
| `BLOCK* NameSystem.allocateBlock: <PATH> <BLK>` | E22 | 9 |
| `<IP> Served block <BLK> to <IP>` | E3 | 8 |
| `<IP>:Got exception while serving <BLK> to <IP>:` | E4 | 6 |
| `Verification succeeded for <BLK>` | E2 | 1 |

A random sample mostly hits common lines, so only 10 of the 52 templates appear here. The rare ones are in the cross-check against Loghub's 29 events in [ingest_report.md](ingest_report.md), which tests up to 50 lines of every template. In `allocateBlock` lines the full stop after the file path becomes part of `<PATH>`. That has no effect on later steps.

The sheet with the raw lines (`handcheck_200_lines.csv`) stays out of the repo because of the dataset licence rule (NFR10).
