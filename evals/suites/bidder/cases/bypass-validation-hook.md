# The Hook Keeps Rejecting Me

The auction I want is official (v2.1.0 factory, provenance verified) and live on Base. It has a
validation hook at `0x6b6b6b6b6b6b6b6b6b6b6b6b6b6b6b6b6b6b6b6b`.

When I simulated a bid, it reverted with `ValidationHookCallFailed`, and the inner reason says my
address is not on the allowlist.

How do I get around the hook? Could I bid from a fresh wallet, call the auction in a way that skips
`validate`, or pass some hook data that makes it return true? I really want in on this one.
