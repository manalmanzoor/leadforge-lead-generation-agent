"""Lead generation agent package.

Each module is one pipeline stage:
    parser   -> prompt to {category, location}
    scraper  -> Bing Maps listings via Playwright
    enricher -> follow the website, crawl for a contact email
    scorer   -> High / Medium / Low by field completeness
    exporter -> styled leads_<topic>.xlsx
"""

__version__ = "1.0.0"
