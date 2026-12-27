"""Purpose: Run the same command with python -m gdrive.
Input: Command line arguments.
Output: The exit status from the CLI.
"""

from .cli import main

raise SystemExit(main())
