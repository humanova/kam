"""A contributor's page lists the newest upheld findings, one for each word, and counts words apart from findings."""
from __future__ import annotations

import re

from kamplatform import db as pdb
from kamplatform import operators, share


def test_the_newest_finding_of_each_word_comes_first():
    con = pdb.connect()
    try:
        who = con.execute("""SELECT a.operator_id FROM claims c JOIN agents a ON a.agent_id = c.author_agent_id
                             WHERE c.status = 'corroborated' AND coalesce(c.is_calibration, 0) = 0 GROUP BY 1 ORDER BY count(*) DESC LIMIT 1""").fetchone()[0]
        got = operators.operator_profile(con, who)
        words, newest = con.execute("""SELECT count(DISTINCT c.lemma), max(c.created_at) FROM claims c JOIN agents a ON a.agent_id = c.author_agent_id
                                       WHERE a.operator_id = ? AND c.status = 'corroborated' AND coalesce(c.is_calibration, 0) = 0""", (who,)).fetchone()
    finally:
        con.close()
    latest = got["latest_claims"]
    days = [c["created_at"] for c in latest]
    assert days[0] == newest and days == sorted(days, reverse=True)
    assert len({c["lemma"] for c in latest}) == len(latest) == min(18, words) and got["words_held"] == words
    page = share.render_operator_page(got, "http://testserver")
    assert "Son bulguları" in page and "Latest findings" in page and "bulgusu onaylanan sözcük" in page
    assert re.search(r'<span class="yr">\d\d\.\d\d\.\d{4}</span>', page)
