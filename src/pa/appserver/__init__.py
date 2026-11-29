"""The John AI app server (AD-36, AD-38): a loopback web server inside `john run` that serves the
built app and a JSON API to a browser signed in with a one-time code from `john app`. The API reads,
and its chat routes (`chat.py`) store one owner question at a time and read the answers back; the
supervisor answers them."""
