"""Command-line entry point for the HubSpot knowledge-base scraper.

The implementation is split by responsibility in the ``hubspot_scraper``
package. Imports below preserve the original module's callable API.
"""

import asyncio

if __package__:
    from .hubspot_scraper import *  # noqa: F403 - compatibility facade
    from .hubspot_scraper import main
else:
    from hubspot_scraper import *  # noqa: F403 - direct-script execution
    from hubspot_scraper import main


if __name__ == "__main__":
    asyncio.run(main())
