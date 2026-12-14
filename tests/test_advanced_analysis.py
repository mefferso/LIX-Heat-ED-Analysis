import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_advanced_analysis as analysis


class PopulationMergeTests(unittest.TestCase):
    def merge(self, population_column, populations, regions):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            header = "date,ldh_region,ed_visits"
            if population_column:
                header += ",health_population_2020"
            dates = [f"2026-07-{i:02}" for i in range(1, len(regions) + 1)]
            data = [header]
            weather = ["date,ldh_region,high_f"]
            for day, rid, pop in zip(dates, regions, populations):
                data.append(f"{day},{rid},2" + (f",{pop}" if population_column else ""))
                weather.append(f"{day},{rid},91")
            (p / "analysis.csv").write_text("\n".join(data) + "\n")
            (p / "weather.csv").write_text("\n".join(weather) + "\n")
            (p / "geography.json").write_text(json.dumps({
                "regions": {"1": {"health_population_extra_2020": 2000}},
                "parishes": [{"region": "1", "population_2020": 8000}],
            }))
            with patch.multiple(analysis, ANALYSIS=p / "analysis.csv",
                                WEATHER=p / "weather.csv", WBGT=p / "no-wbgt.csv",
                                CONFIG=p / "geography.json"):
                return analysis.merge_data()

    def test_complete_integer_population_is_preserved(self):
        result = self.merge(True, [12000, 13000], [1, 1])
        self.assertEqual(result["health_population_2020"].tolist(), [12000, 13000])
        self.assertAlmostEqual(result.loc[0, "ed_visits_per_100k"], 2 / 12000 * 100000)

    def test_missing_invalid_and_unmapped_populations(self):
        result = self.merge(True, [0, "", "bad", 12000, -1], [1, 1, 1, 1, 9])
        self.assertEqual(result["health_population_2020"].iloc[:4].tolist(),
                         [10000, 10000, 10000, 12000])
        self.assertTrue(analysis.pd.isna(result.loc[4, "health_population_2020"]))

    def test_legacy_csv_uses_config(self):
        result = self.merge(False, [None], [1])
        self.assertEqual(result.loc[0, "health_population_2020"], 10000)
