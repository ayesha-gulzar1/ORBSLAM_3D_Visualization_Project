# logger.py
import logging
import colorlog
import os

# Create a logger
logger = logging.getLogger("AIBIMZ")
logger.setLevel(logging.INFO)  # Show all logs from INFO up

# Disable HTTP request logging to reduce verbosity
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("openai").setLevel(logging.WARNING)

# Ensure the directory exists
log_directory = "logs"
os.makedirs(log_directory, exist_ok=True)

# Create a handler for file output with utf-8 encoding
file_handler = logging.FileHandler(
    os.path.join(log_directory, "app.log"), encoding="utf-8"
)

# Create a handler for console output
console_handler = logging.StreamHandler()

# Create a formatter with color for console and normal for file
formatter = colorlog.ColoredFormatter(
    "%(log_color)s%(asctime)s p%(process)s {%(pathname)s:%(lineno)d} %(levelname)s - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    log_colors={
        "DEBUG": "cyan",
        "INFO": "green",
        "WARNING": "yellow",
        "ERROR": "red",
        "CRITICAL": "bold_red",
    },
)

# Attach formatter to handlers
file_handler.setFormatter(formatter)
console_handler.setFormatter(formatter)

# Add handlers to the logger (avoid duplicate handlers)
if not logger.handlers:
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
else:
    # If rerunning in interactive mode, remove all handlers then add them
    logger.handlers.clear()
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
