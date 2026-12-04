---
name: muninn-tool-output
description: Turn the storage of full tool output on or off with `muninn tool-output`. Use only when the user asks to keep or stop keeping tool output in muninn memory.
allow_implicit_invocation: false
---

# muninn tool-output

```sh
muninn tool-output status
muninn tool-output off
muninn tool-output on
```

The answer is `{"tool_output": "on"}` or `{"tool_output": "off"}`.
With `off`, new reads make no `tool_output` events. Events that are in the store stay.
The raw line archive keeps all lines.
Use `muninn scrub` or `muninn erase` to remove text from the store.
