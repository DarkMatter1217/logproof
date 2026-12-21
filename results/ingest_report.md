# Ingest report

Produced by `logproof ingest`. Numbers come straight from Postgres.

| Check | Value |
|---|---|
| Lines loaded | 11,175,629 |
| Drain3 templates | 52 |
| Label rows (anomaly_label.csv) | 575,061 |
| Label file: Normal / Anomaly | 558,223 / 16,838 |
| Sessions built | 575,061 |
| Sessions: Normal / Anomaly | 558,223 / 16,838 |
| Blocks in the log with no label | 0 |
| Labels with no lines in the log | 0 |
| Time taken | 96 s |

## Templates and the Loghub cross-check

Each Drain3 template was compared with Loghub's 29 hand-made templates on up to 50 sample lines. `Loghub match` shows which Loghub event those lines fall under.

| ID | Lines | Loghub match | Drain3 template |
|---|---|---|---|
| 1 | 1,723,232 | E5 | `Receiving block <BLK> src: <IP> dest: <IP>` |
| 2 | 575,061 | E22 | `BLOCK* NameSystem.allocateBlock: <PATH> <BLK>` |
| 3 | 1,706,679 | E11 | `PacketResponder <NUM> for block <BLK> terminating` |
| 4 | 1,706,514 | E9 | `Received block <BLK> of size <NUM> from <IP>` |
| 5 | 1,719,741 | E26 | `BLOCK* NameSystem.addStoredBlock: blockMap updated: <IP> is added to <BLK> size <NUM>` |
| 6 | 7,097 | E6 | `Received block <BLK> src: <IP> dest: <IP> of size <NUM>` |
| 7 | 6,937 | E16 | `<IP>:Transmitted block <BLK> to <IP>` |
| 8 | 165 | E18 | `<IP> Starting thread to transfer block <BLK> to <IP>, <IP>` |
| 9 | 165 | E25 | `BLOCK* ask <IP> to replicate <BLK> to datanode(s) <IP> <IP>` |
| 10 | 428,726 | E3 | `<IP> Served block <BLK> to <IP>` |
| 11 | 6,837 | E25 | `BLOCK* ask <IP> to replicate <BLK> to datanode(s) <IP>` |
| 12 | 6,837 | E18 | `<IP> Starting thread to transfer block <BLK> to <IP>` |
| 13 | 120,036 | E2 | `Verification succeeded for <BLK>` |
| 14 | 13 | E7 | `writeBlock <BLK> received exception java.net.SocketTimeoutException` |
| 15 | 19 | E10 | `PacketResponder <BLK> <NUM> Exception java.io.EOFException` |
| 16 | 3,226 | E7 | `writeBlock <BLK> received exception java.io.IOException: Could not read from stream` |
| 17 | 1,402,047 | E21 | `Deleting block <BLK> file <PATH>` |
| 18 | 1,464 | E13 | `Receiving empty packet for block <BLK>` |
| 19 | 75 | E14 | `Exception in receiveBlock for block <BLK> java.io.IOException: Connection reset by peer` |
| 20 | 75 | E7 | `writeBlock <BLK> received exception java.io.IOException: Connection reset by peer` |
| 21 | 975 | E27 | `BLOCK* NameSystem.addStoredBlock: Redundant addStoredBlock request received for <BLK> on <IP> size <NUM>` |
| 22 | 22 | E10 | `PacketResponder <BLK> <NUM> Exception java.net.SocketTimeoutException: <NUM> millis timeout while waiting for channel to be ready for read. ch : java.nio.channels.SocketChannel[connected local=<IP> remote=<IP>]` |
| 23 | 33 | E10 | `PacketResponder <BLK> <NUM> Exception java.io.InterruptedIOException: Interruped while waiting for IO on channel java.nio.channels.SocketChannel[connected local=<IP> remote=<IP>]. <NUM> millis timeout left.` |
| 24 | 56 | E14 | `Exception in receiveBlock for block <BLK> <*>` |
| 25 | 47 | E7 | `writeBlock <BLK> received exception java.io.EOFException` |
| 26 | 49 | E8 | `PacketResponder <NUM> for block <BLK> Interrupted.` |
| 27 | 65 | E15 | `Changing block file offset of block <BLK> from <NUM> to <NUM> meta file offset to <NUM>` |
| 28 | 34 | E12 | `<IP>:Exception writing block <BLK> to mirror <IP>` |
| 29 | 16 | E14 | `Exception in receiveBlock for block <BLK> java.io.InterruptedIOException: Interruped while waiting for IO on channel java.nio.channels.SocketChannel[connected local=<IP> remote=<IP>]. <NUM> millis timeout left.` |
| 30 | 7 | E7 | `writeBlock <BLK> received exception java.io.InterruptedIOException: Interruped while waiting for IO on channel java.nio.channels.SocketChannel[connected local=<IP> remote=<IP>]. <NUM> millis timeout left.` |
| 31 | 6 | E10 | `PacketResponder <BLK> <NUM> Exception java.io.IOException: Broken pipe` |
| 32 | 9 | E7 | `writeBlock <BLK> received exception java.io.IOException: Block <BLK> is valid, and cannot be written to.` |
| 33 | 9 | E17 | `<IP>:Failed to transfer <BLK> to <IP> got java.io.IOException: Connection reset by peer` |
| 34 | 1,396,174 | E23 | `BLOCK* NameSystem.delete: <BLK> is added to invalidSet of <IP>` |
| 35 | 5,545 | E20 | `Unexpected error trying to delete block <BLK>. BlockInfo not found in volumeMap.` |
| 36 | 1,288 | E28 | `BLOCK* NameSystem.addStoredBlock: addStoredBlock request received for <BLK> on <IP> size <NUM> But it does not belong to any file.` |
| 37 | 356,207 | E4 | `<IP>:Got exception while serving <BLK> to <IP>:` |
| 38 | 11 | E10 | `PacketResponder <BLK> <NUM> Exception java.io.IOException: Connection reset by peer` |
| 39 | 5 | E14 | `Exception in receiveBlock for block <BLK> java.net.SocketTimeoutException: <NUM> millis timeout while waiting for channel to be ready for write. ch : java.nio.channels.SocketChannel[connected local=<IP> remote=<IP>]` |
| 40 | 15 | E7 | `writeBlock <BLK> received exception java.net.SocketTimeoutException: <NUM> millis timeout while waiting for channel to be ready for <*> ch : java.nio.channels.SocketChannel[connected local=<IP> remote=<IP>]` |
| 41 | 7 | E7 | `writeBlock <BLK> received exception java.nio.channels.ClosedByInterruptException` |
| 42 | 5 | E19 | `Reopen Block <BLK>` |
| 43 | 10 | E10 | `PacketResponder <BLK> <NUM> Exception java.nio.channels.ClosedByInterruptException` |
| 44 | 4 | E24 | `BLOCK* Removing block <BLK> from neededReplications as it does not belong to any file.` |
| 45 | 47 | E29 | `PendingReplicationMonitor timed out block <BLK>` |
| 46 | 11 | E7 | `writeBlock <BLK> received exception java.io.IOException: Interrupted receiveBlock` |
| 47 | 5 | E10 | `PacketResponder <BLK> <NUM> Exception java.io.InterruptedIOException: Interruped while waiting for IO on channel java.nio.channels.SocketChannel[closed]. <NUM> millis timeout left.` |
| 48 | 1 | E7 | `writeBlock <BLK> received exception java.net.NoRouteToHostException: No route to host` |
| 49 | 5 | E7 | `writeBlock <BLK> received exception java.io.IOException: Broken pipe` |
| 50 | 10 | E1 | `Adding an already existing block <BLK>` |
| 51 | 3 | E14 | `Exception in receiveBlock for block <BLK> java.io.IOException: Broken pipe` |
| 52 | 2 | E10 | `PacketResponder <BLK> <NUM> Exception java.io.IOException: The stream is closed` |

Loghub events covered by at least one Drain3 template: 29 of 29.

Data folder: `HDFS_v1`
