# Errors: cloud_server-replica

## Outcome Codomain

Every module declares its complete set of end states. Values are module-defined; classes follow plan-builder §12.1. In-progress outcomes carry a monotonic `received_at` / `finished_at` stamp (data-schema `Utterance`, `Receipt`).

| Module | Value | Class | Means | Emitted at |
| ------ | ----- | ----- | ----- | ---------- |
| A1 front | `routed` | ok | request matched a host/port route and the handler answered | log event `replica.request` |
| A1 front | `no_route` | failed | host/port/path not in the route table; 404 returned | log event `replica.request` (outcome=no_route) |
| A1 front | `tls_failed` | failed | client handshake failed (CA not trusted) | log event `replica.tls` |
| A1 front | n/a (every request is either routed or rejected) | empty | — | n/a (no request means no emission) |
| A1 front | `not_listening` | not-run | port not allocated or bind refused; process exits 2 | `server/replica/main.py` exit 2 |
| A1 front | n/a (routing is deterministic) | indeterminate | — | n/a (deterministic table lookup) |
| A2 stubs | `stub_ok` | ok | canned body returned (TV-5..TV-8) | log event `replica.stub` |
| A2 stubs | `stub_error` | failed | body construction raised; 500 returned | log event `replica.stub` |
| A2 stubs | n/a (stubs always return a body) | empty | — | n/a |
| A2 stubs | `disabled` | not-run | endpoint disabled in config | log event `replica.stub` (outcome=disabled) |
| A2 stubs | n/a (canned) | indeterminate | — | n/a |
| A3 nlu | `answered` | ok | IntentProtocol with code "200" returned | log event `replica.nlu` |
| A3 nlu | `hook_error` | failed | AgentHook raised or timed out; IntentProtocol code "500" | log event `replica.nlu` |
| A3 nlu | `ack_only` | empty | business intent with no rule; `{code:"200",sid}` | log event `replica.nlu` (outcome=ack_only) |
| A3 nlu | `bad_form` | not-run | required form keys missing; 400 | log event `replica.nlu` |
| A3 nlu | `unmapped_reply` | indeterminate | Reply kind could not be mapped to a known handler (protocol-notes §2.2) | log event `replica.nlu` |
| A4 h2asr | `final_sent` | ok | final result with end_flag 1 sent | log event `replica.asr` |
| A4 h2asr | `stream_error` | failed | framing decode failed or stream reset | log event `replica.asr` |
| A4 h2asr | `no_audio` | empty | session closed with zero audio packets | log event `replica.asr` |
| A4 h2asr | `not_h2` | not-run | client did not speak HTTP/2 (Qnet wire unknown) | log event `replica.asr` |
| A4 h2asr | `undecoded` | indeterminate | bytes received but framing not recognised; raw saved under secret dir | log event `replica.asr` |
| A4 h2tts | `audio_sent` | ok | multipart audio with err_no 0 | log event `replica.tts` |
| A4 h2tts | `tts_error` | failed | SpeechBackend failed; JSON `{err_no,err_msg}` | log event `replica.tts` |
| A4 h2tts | `empty_text` | empty | `tex` empty; JSON error returned | log event `replica.tts` |
| A4 h2tts | `no_backend` | not-run | no SpeechBackend configured | log event `replica.tts` |
| A4 h2tts | n/a (format is placeholder until M2) | indeterminate | — | n/a |
| A5 acceptance | `ok` (exit 0) | ok | milestone receipt passes all checks | `work/replica/emu/<m>-<UTC>/receipt.json` |
| A5 acceptance | `failed` (exit 1) | failed | a check failed or the emulator lost adb mid-run | receipt.json |
| A5 acceptance | `empty` (exit 3) | empty | run completed but no replica flow was observed | receipt.json |
| A5 acceptance | `not-run` (exit 4) | not-run | precondition missing (AVD, replica not listening, gate not approved) | receipt.json |
| A5 acceptance | `indeterminate` (exit 5) | indeterminate | flows seen but playback/volume evidence ambiguous | receipt.json |

## Error Catalogue

| Code | Condition | Surface | Recovery |
| ---- | --------- | ------- | -------- |
| `REPLICA_PORT_UNALLOCATED` | start without a port_registry allocation in 8120–8127 | stderr, exit 2 | allocate via port_registry (task 2.1) |
| `REPLICA_BIND_FAILED` | port in use | stderr, exit 2 | release or pick spare 8126–8127, update DD-4 |
| `REPLICA_TLS_UNTRUSTED` | client rejects our CA | `replica.tls` event | reinstall CA into AVD user store (`emu-mitm.sh` hook) |
| `REPLICA_SCHEMA_VIOLATION` | a response fails its schema in `work/replica/schemas/` | `check_vectors.py` exit 1 | fix handler; if live evidence contradicts schema, update schema + protocol-notes first |
| `REPLICA_HOOK_TIMEOUT` | AgentHook > 3 s | `replica.nlu` outcome=hook_error | fall back to rule table reply; log |
| `REPLICA_QNET_UNDECODED` | h2asr cannot parse Qnet stream | `replica.asr` outcome=undecoded | task 1.3 capture analysis; fallback text-asr/v1 path (design Risks) |
| `REPLICA_GATE_UNAPPROVED` | a step needs the real device or router without an approval event | run-m1.sh exit 4 + `[BRNS-ASK]` | wait for user approval of G-DEV / G-NET |
| `REPLICA_SECRET_LEAK` | leak guard finds a secret value in a tracked path | task 3.3 exit 1 | move raw data to `work/recon/secret/`, scrub, re-run |
