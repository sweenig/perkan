# AI-assisted tools generated or optimized code for rendering Perkan's pages for the jsdom tests; human developers reviewed, tested, and validated it for security and reproducibility.
"""Render the real pages with Flask into a directory (argument 1), for tests/js. Uses a throwaway database."""
import os
import sys
import tempfile

os.environ['PERKAN_DATA_DIR'] = tempfile.mkdtemp(prefix='perkan-render-')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import app  # noqa: E402

out = sys.argv[1]
os.makedirs(out, exist_ok=True)
client = app.app.test_client()
for name, url in (('board', '/'), ('list', '/list'), ('sprints', '/sprints'), ('projectsummary', '/projectsummary'), ('burnup', '/burnup')):
    r = client.get(url)
    assert r.status_code == 200, (url, r.status_code)
    with open(os.path.join(out, name + '.html'), 'wb') as f:
        f.write(r.data)

# the blank card page (New Task): /card/new
r = client.get('/card/new')
assert r.status_code == 200, r.status_code
with open(os.path.join(out, 'cardnew.html'), 'wb') as f:
    f.write(r.data)

# the card page is rendered with a card that exists, so its script loads the card instead of the "not found" message
with app.app.test_request_context('/card/c1'):
    with open(os.path.join(out, 'card.html'), 'w', encoding='utf-8') as f:
        f.write(app.render_template('card.html', card_id='c1', found=True))
