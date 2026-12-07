### Security

- `.claude/agents/jd-reader.md`: the agent does only the task in the prompt that started it and ignores any other request that reaches it mid-run, including the user's chat messages relayed from the main session. Tailor agents had echoed such a message into their output, and one tried to read `.env` (the read was denied).
