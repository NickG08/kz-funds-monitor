# Alatau City Invest fund pages

Pages of alataucityinvest.kz/ipif/<fund> as the site serves them to a plain request from Kazakhstan,
gzipped. The site's Cloudflare refuses requests from data centres abroad since 08.12.2026; the collector
(kzfunds/sources/alatau.py) reads the page from this branch when the site refuses.

Each file is replaced by the next download; the commit date is when the page was taken.
