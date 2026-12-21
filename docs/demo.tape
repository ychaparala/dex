# Records docs/demo.gif, a 10-15 second demo of dex in zsh.
# Needs vhs (https://github.com/charmbracelet/vhs), zsh, duckdb and dex-cli. Run from the repo root:
#
#   vhs docs/demo.tape
#
# The key presses below expect this answer from dex-cli 0.2.0. If yours differs, change the count after Right:
#   FILE=sales.parquet LIMIT=20 && duckdb -c "select * from '$FILE' limit $LIMIT"

Output docs/demo.gif

Require zsh
Require duckdb
Require dex

Set Shell zsh
Set FontSize 18
Set Width 1200
Set Height 500
Set Padding 20
Set TypingSpeed 60ms

# Off camera: emacs keys, the integration, sample data in a temp folder, and one request to load the model.
Hide
Type@5ms `bindkey -e; cd "$(mktemp -d)"; eval "$(dex --init zsh)"`
Enter
Type@5ms `duckdb -c "copy (select i as order_id, i * 3 as amount from range(1, 101) t(i)) to 'sales.parquet'"`
Enter
Type@5ms `command dex show the first 20 rows of sales.parquet; clear; print rea''dy`
Enter
Wait+Screen@120s /ready/
Type@5ms "clear"
Enter
Sleep 500ms
Show

# The request. The command lands on the next prompt, ready to edit.
Type "dex show the first 20 rows of sales.parquet"
Sleep 500ms
Enter
Wait+Screen@60s /LIMIT=20/
Sleep 2s

# Change LIMIT=20 to LIMIT=5, then run it.
Ctrl+A
Right@50ms 27
Backspace@200ms 2
Type "5"
Sleep 1s
Enter
Sleep 4s
