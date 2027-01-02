import io
import sys
import unittest
import urllib.error
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import veille


def item(title, source="Exemple", days=1, url=None, **extra):
    return {
        "title": title,
        "source": source,
        "url": url or f"https://exemple.org/{abs(hash(title))}",
        "date": veille.iso(veille.NOW - timedelta(days=days)),
        "summary": extra.pop("summary", ""),
        **extra,
    }


class UrlTests(unittest.TestCase):

    def test_clean_url_removes_tracking(self):
        url = "https://www.site.fr/article/?utm_source=rss&utm_medium=feed&id=4&fbclid=x#haut"
        self.assertEqual(veille.clean_url(url), "https://www.site.fr/article/?id=4")

    def test_url_key_ignores_scheme_www_slash_and_amp(self):
        a = veille.url_key("http://www.site.fr/article/amp?utm_campaign=x")
        b = veille.url_key("https://site.fr/article/")
        self.assertEqual(a, b)

    def test_google_news_oc_parameter(self):
        a = veille.url_key("https://news.google.com/rss/articles/CBMiabc?oc=5")
        self.assertEqual(a, "news.google.com/rss/articles/CBMiabc")

    def test_source_key_normalises_spacing_and_domain(self):
        self.assertEqual(veille.source_key("French Breaches"), veille.source_key("FrenchBreaches"))
        self.assertEqual(veille.source_key("www.docker.com"), veille.source_key("Docker"))


class MatcherTests(unittest.TestCase):

    def test_word_boundaries_and_plural(self):
        m = veille.TermMatcher(["kali", "noyau"])
        self.assertTrue(m.search("Kali Linux 2026.4 est disponible"))
        self.assertFalse(m.search("Le kalimba, instrument africain"))
        self.assertTrue(m.search("Les noyaux Linux 6.18 et 6.19"))

    def test_prefix_terms_with_dot(self):
        m = veille.TermMatcher(["linux 6."])
        self.assertTrue(m.search("Linux 6.19 apporte un nouvel ordonnanceur"))

    def test_strong_terms(self):
        m = veille.TermMatcher(["alpine linux", "alpine"])
        self.assertTrue(m.strong_in("Alpine Linux 3.25 publiée"))
        self.assertFalse(m.strong_in("Alpine victime d'une cyberattaque"))


class FeedTests(unittest.TestCase):

    def test_tolerates_bad_entities_and_control_chars(self):
        xml = (b'<?xml version="1.0" encoding="utf-8"?>\n<rss><channel><item>'
               b"<title>Docker &amp; Compose &nbsp;R&D \x0b 2.0</title>"
               b"<link>https://exemple.org/a?utm_source=rss</link>"
               b"<pubDate>Mon, 14 Dec 2026 10:00:00 GMT</pubDate>"
               b"<description>Texte &eacute;crit</description></item></channel></rss>")
        items = veille.parse_feed(xml, "Exemple")
        self.assertEqual(len(items), 1)
        self.assertIn("R&D", items[0]["title"])
        self.assertEqual(items[0]["summary"], "Texte écrit")

    def test_guid_and_content_encoded_fallbacks(self):
        xml = (b'<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel><item>'
               b"<title>Titre</title><guid>https://exemple.org/b</guid>"
               b"<content:encoded><![CDATA[<p>Contenu complet</p>]]></content:encoded>"
               b"</item></channel></rss>")
        items = veille.parse_feed(xml, "Exemple")
        self.assertEqual(items[0]["url"], "https://exemple.org/b")
        self.assertEqual(items[0]["summary"], "Contenu complet")

    def test_latin1_declaration(self):
        xml = ('<?xml version="1.0" encoding="iso-8859-1"?><rss><channel><item><title>Sécurité &amp; réseau &copy;</title>'
               "<link>https://exemple.org/c</link></item></channel></rss>").encode("latin-1")
        items = veille.parse_feed(xml, "Exemple")
        self.assertEqual(items[0]["title"], "Sécurité & réseau ©")


class FetchTests(unittest.TestCase):

    def test_retries_transient_errors(self):
        ok = mock.MagicMock()
        ok.__enter__.return_value = ok
        ok.read.return_value = b"ok"
        ok.headers = {}
        err = urllib.error.HTTPError("https://x", 503, "busy", {}, io.BytesIO())
        with mock.patch.object(veille.urllib.request, "urlopen", side_effect=[err, ok]) as op, \
                mock.patch.object(veille.time, "sleep"):
            self.assertEqual(veille.fetch("https://x"), b"ok")
        self.assertEqual(op.call_count, 2)

    def test_does_not_retry_client_errors(self):
        err = urllib.error.HTTPError("https://x", 404, "absent", {}, io.BytesIO())
        with mock.patch.object(veille.urllib.request, "urlopen", side_effect=[err]) as op, \
                mock.patch.object(veille.time, "sleep"):
            with self.assertRaises(urllib.error.HTTPError):
                veille.fetch("https://x")
        self.assertEqual(op.call_count, 1)


class GroupingTests(unittest.TestCase):

    def test_translation_from_same_outlet_is_grouped(self):
        fr = item("McDonald's débarque sur Discord pour livrer des burgers aux joueurs en pleine partie",
                  "FrenchBreaches", lang="fr")
        en = item("McDonald's lands on Discord to deliver burgers to players mid-game", "French Breaches", lang="en")
        heads = veille.group_stories([fr, en], ["discord"])
        self.assertEqual(len(heads), 1)
        self.assertEqual(len(heads[0]["also"]), 1)

    def test_bulletins_from_same_outlet_stay_separate(self):
        a = item("Multiples vulnérabilités dans le noyau Linux de Debian (11 décembre 2026)", "CERT-FR")
        b = item("Multiples vulnérabilités dans le noyau Linux d'Ubuntu (11 décembre 2026)", "CERT-FR")
        self.assertEqual(len(veille.group_stories([a, b], ["linux kernel"])), 2)

    def test_same_cve_is_grouped(self):
        a = item("Faille critique CVE-2026-1234 dans Docker Desktop", "Zataz")
        b = item("Docker fixes CVE-2026-1234 container escape", "BleepingComputer")
        self.assertEqual(len(veille.group_stories([a, b], ["docker"])), 1)

    def test_different_versions_are_not_grouped(self):
        a = item("Proxmox VE 9.1 est disponible", "IT-Connect")
        b = item("Proxmox VE 9.0 est disponible", "Korben", days=20)
        self.assertEqual(len(veille.group_stories([a, b], ["proxmox"])), 2)

    def test_no_chaining_between_unrelated_stories(self):
        items = [
            item("Wildcat Lake-R emerges in Linux kernel patches", "Foro3D"),
            item("Linux kernel patch proposes L2 cache isolation", "NeoTeo"),
            item("Rust drivers land in Linux kernel for Apple GPUs", "Phoronix"),
            item("Torvalds rants about a 41,000-line patch", "ZDNET"),
        ]
        heads = veille.group_stories(items, ["linux kernel", "kernel"])
        self.assertGreaterEqual(len(heads), 3)


class FilterTests(unittest.TestCase):

    def setUp(self):
        veille.RELEVANCE = veille.Relevance({"seuil": 25})
        self.filter = veille.NewsFilter({"titres_exclus": [r"\bpromo\b"], "sources_exclues": ["spamnews"]})

    def test_context_drops_homonyms(self):
        m = veille.TermMatcher(["alpine linux", "alpine"])
        ctx = veille.context_re(["linux", "musl", "conteneur"])
        bad = item("Le fabricant Alpine victime d'une cyberattaque sur sa boutique", "Cyberattaque.org")
        good = item("Alpine 3.25 : l'image conteneur passe à musl 1.3", "Linuxiac")
        strong = item("Alpine Linux autorise les contributions assistées par IA", "Brief IA")
        self.assertFalse(self.filter.ok(bad, m, ctx))
        self.assertTrue(self.filter.ok(good, m, ctx))
        self.assertTrue(self.filter.ok(strong, m, ctx))
        self.assertEqual(self.filter.reasons.get("hors contexte"), 1)

    def test_reference_summary_only(self):
        m = veille.TermMatcher(["docker"])
        ref = item("OpenMRS - Le dossier médical libre des cliniques", "Korben", reference=True,
                   summary="Un logiciel que l'on installe avec Docker en quelques minutes.")
        news = item("Un article sans rapport", "Exemple", summary="docker")
        self.assertTrue(self.filter.ok(ref, m))
        self.assertFalse(ref["in_title"])
        self.assertFalse(self.filter.ok(news, m))

    def test_banned_title_and_source(self):
        m = veille.TermMatcher(["docker"])
        self.assertFalse(self.filter.ok(item("Docker promo de Noël", "Exemple"), m))
        self.assertFalse(self.filter.ok(item("Docker 29 est sorti", "SpamNews"), m))


class RelevanceTests(unittest.TestCase):

    def setUp(self):
        self.rel = veille.Relevance({"seuil": 25, "sources_fiables": ["Phoronix"], "sources_faibles": ["Medium"]})

    def test_summary_only_reference_without_signal_is_dropped(self):
        n = item("OpenMRS - Le dossier médical libre", "Korben", reference=True, in_title=False)
        self.rel.score(n)
        self.assertFalse(self.rel.keep(n))

    def test_reference_does_not_also_get_trusted_bonus(self):
        rel = veille.Relevance({"sources_fiables": ["Korben"]})
        n = item("OpenMRS - Le dossier médical libre", "Korben", reference=True, in_title=False)
        rel.score(n)
        self.assertNotIn("média reconnu", n["relevance_why"])

    def test_tutorial_penalty(self):
        n = item("Linux : comment connaître la version du noyau", "JustGeek", days=15)
        self.rel.score(n)
        self.assertIn("tutoriel", n["relevance_why"])
        self.assertFalse(self.rel.keep(n))

    def test_security_reference_in_summary_is_kept(self):
        n = item("Une faille critique exploitée dans les conteneurs", "Zataz", reference=True, in_title=False)
        self.rel.score(n)
        self.assertTrue(self.rel.keep(n))

    def test_official_always_kept(self):
        n = item("Le blog de l'équipe", "docker.com", days=25, official=True)
        self.rel.score(n)
        self.assertTrue(self.rel.keep(n))

    def test_ordering(self):
        release = item("Linux 6.19 released with new scheduler", "Phoronix")
        opinion = item("Why Linux kernel still wins for me?", "Medium", days=12)
        self.assertGreater(self.rel.score(release), self.rel.score(opinion))
        self.assertFalse(self.rel.keep(opinion))

    def test_coverage_bonus(self):
        n = item("Docker 29 est disponible", "Exemple")
        alone = self.rel.score(dict(n))
        n["also"] = [{"source": "Autre", "url": "https://a"}, {"source": "Encore", "url": "https://b"}]
        self.assertGreater(self.rel.score(n), alone)

    def test_custom_weights(self):
        rel = veille.Relevance({"seuil": 90, "poids": {"titre": 50}})
        self.assertEqual(rel.w["titre"], 50)
        self.assertEqual(rel.w["seuil"], 90)


class HistoryTests(unittest.TestCase):

    def test_known_story_under_new_url_is_not_new(self):
        old = (veille.NOW - timedelta(days=3)).strftime("%Y-%m-%d")
        history = {"exemple.org/a": old}
        results = [{"news": [item("Docker 29 est disponible", url="https://www.exemple.org/a/?utm_source=x")],
                    "releases": []}]
        veille.mark_new(results, history)
        self.assertFalse(results[0]["news"][0]["new"])

    def test_same_title_elsewhere_is_not_new(self):
        old = (veille.NOW - timedelta(days=3)).strftime("%Y-%m-%d")
        history = {"t:" + veille.title_key("Docker 29 est disponible"): old, "x": old}
        results = [{"news": [item("Docker 29 est disponible - Autre média", url="https://autre.fr/b")],
                    "releases": []}]
        veille.mark_new(results, history)
        self.assertFalse(results[0]["news"][0]["new"])

    def test_new_story_is_new(self):
        history = {"x": (veille.NOW - timedelta(days=3)).strftime("%Y-%m-%d")}
        results = [{"news": [item("Docker 30 est disponible", url="https://autre.fr/c")], "releases": []}]
        veille.mark_new(results, history)
        self.assertTrue(results[0]["news"][0]["new"])


class FallbackTests(unittest.TestCase):

    def test_reuses_previous_news_when_sources_fail(self):
        prev = {"results": [{"name": "Docker", "news": [item("Docker 29 est disponible", "Exemple")]}]}
        results = [{"name": "Docker", "news": [], "news_failed": ["news"]}]
        veille.reuse_previous_news(results, prev)
        self.assertEqual(len(results[0]["news"]), 1)
        self.assertTrue(results[0]["news_stale"])
        self.assertNotIn("news_failed", results[0])

    def test_reuses_only_failed_kind(self):
        prev = {"results": [{"name": "Docker", "news": [
            item("Le blog officiel annonce Docker 29", "docker.com", official=True),
            item("Docker 29 est disponible", "Exemple")]}]}
        results = [{"name": "Docker", "news": [], "news_failed": ["official"]}]
        veille.reuse_previous_news(results, prev)
        self.assertEqual([n["source"] for n in results[0]["news"]], ["docker.com"])

    def test_reference_cache_used_on_failure(self):
        cached = {"Korben": [item("Docker 29 est disponible", "Korben", reference=True)]}
        with mock.patch.object(veille, "fetch", side_effect=OSError("hors ligne")):
            items, cache = veille.fetch_references([{"name": "Korben", "url": "https://k/feed"}], cached)
        self.assertEqual(len(items), 1)
        self.assertEqual(len(cache["Korben"]), 1)


if __name__ == "__main__":
    unittest.main()
