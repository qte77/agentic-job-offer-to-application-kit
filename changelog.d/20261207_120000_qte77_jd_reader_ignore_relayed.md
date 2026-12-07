### Security

- `.claude/agents/jd-reader.md`: the agent does only the task in the prompt that started it and ignores any other request that reaches it mid-run, including the user's chat messages relayed from the main session. Returning the answer in the format the task asks for is exempt. A tailor run had echoed such a message into its output, and one tried to read `.env` (the read was denied).
