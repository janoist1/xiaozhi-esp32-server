"""ai-robot: how long a tool may take, and what a child hears when one fails. The reason itself is only for the log."""

FAILED = "Ez most nem sikerült. Próbáljuk meg egy kicsit később!"

# Looking for the bag (5 s), the download and the Bluetooth upload (about 20 s) together do not fit into the usual 30 s. The robot
# does not stop when the server gives up: the child would hear of a failure, and then the picture appears.
# The chooser on the board may search first, and looks at the bag again afterwards.
_SLOW = {"self_bag_show_anim": 60, "bag_board": 110}


def time_limit(tool, usual):
    return max(usual, _SLOW.get(tool, 0))
