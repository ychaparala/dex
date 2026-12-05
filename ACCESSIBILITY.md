# Accessibility

dex is a command-line tool: you type a request, and it prints one shell command on stdout and any warning or hint on
stderr. It has no graphical interface.

## What dex does

- **Plain text only.** Output is plain text with no colour, no spinners and no box drawing, so screen readers and
  braille displays read it as written.
- **Warnings are words, not colour.** A destructive-looking command gets a written warning on stderr and exit code 3,
  so the signal doesn't depend on seeing colour.
- **Everything works from the keyboard.** The zsh integration puts the command on your prompt to edit with your
  shell's usual keys. Its Ctrl-X Ctrl-D binding is optional; typing `dex ...` works the same.
- **Scripts and pipes.** Without a terminal (`x=$(dex ...)`, a pipe), dex never asks a question and only prints.

## Known limitations

- The install question (`[y/N]`) appears only in the zsh integration and waits for one key. Enter, n or Ctrl-C skips it.
- The zsh integration moves the cursor to the first `<placeholder>`. Some screen readers may not announce the move.
- Help text and messages are English only.

## Reporting a barrier

If something in dex is hard to use with your setup, please open an issue describing your setup (OS, shell, screen
reader or other assistive tool) and what got in the way.
