"""Isolated Windows companion, retaining the extension's normal on/off lifecycle."""
import sys
from browser_profile import ADDON, PORT, ORIGIN
from profile_8gb import configure
import ego_companion as companion

configure()
companion.PORT = PORT
companion.HOST = f'127.0.0.1:{PORT}'
companion.HOME_URL = 'http://' + companion.HOST
companion.EXT_ORIGIN = ORIGIN
companion.EXT_DIR = ADDON

if __name__ == '__main__':
    companion.run(open_page=False, plugin_host=True)
