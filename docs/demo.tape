# DEMO, not an experiment: shedding ON, then OFF, at 6x for 60 s each on the local k3d cluster.
# Needs the cluster and monitoring (scripts/cluster-up.sh, scripts/monitoring-up.sh).
# Record from the repo root: vhs docs/demo.tape   (played back at 4x)
Output docs/demo.gif

Set Shell "bash"
Set FontSize 14
Set Width 1320
Set Height 560
Set Padding 16
Set TypingSpeed 25ms
Set PlaybackSpeed 4

Hide
Type "export PS1='$ ' && clear"
Enter
Show

Type "scripts/demo.sh on"
Enter
Wait+Screen@300s /load stopped/
Sleep 3s

Type "clear"
Enter
Type "scripts/demo.sh off"
Enter
Wait+Screen@300s /load stopped/
Sleep 4s
