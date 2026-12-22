"""
When a remote procedure's cron expression fires (jaaql/utilities/cron.py), which JAAQL asks once a minute for each of them. The day of the
week counts from Sunday, 0 or 7, as cron's does: up to 5.3.43 it was compared with Python's weekday(), Monday 0, so that a job of a named
or numbered day ran one day late.

    python -m unittest jaaql.test.test_cron
"""
import unittest
from datetime import datetime, timedelta

from jaaql.utilities.cron import check_if_should_fire_cron

SUNDAY = datetime(2026, 12, 20, 17, 16)
WEEK = [SUNDAY + timedelta(days=day) for day in range(7)]
NAMES = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"]


def days_fired(day_of_week: str, day_of_month: str = "*") -> list:
    return [name for name, now in zip(NAMES, WEEK) if check_if_should_fire_cron("16 17 %s * %s" % (day_of_month, day_of_week), now=now)]


class TestCron(unittest.TestCase):

    def test_a_named_or_numbered_day_fires_on_that_day(self):
        for number, name in enumerate(NAMES):
            for day in (name, name.lower(), str(number)):
                with self.subTest(day):
                    self.assertEqual([name], days_fired(day))
        self.assertEqual(["SUN"], days_fired("7"))

    def test_lists_ranges_and_steps_of_days(self):
        self.assertEqual(["MON", "TUE", "WED", "THU", "FRI"], days_fired("1-5"))
        self.assertEqual(["SUN", "FRI", "SAT"], days_fired("5-7"))
        self.assertEqual(["SUN", "SAT"], days_fired("SAT,SUN"))
        self.assertEqual(["SUN", "TUE", "THU", "SAT"], days_fired("*/2"))
        self.assertEqual(NAMES, days_fired("*"))

    def test_a_day_of_the_month_or_a_day_of_the_week(self):
        self.assertEqual(["MON", "WED"], days_fired("WED", day_of_month="21"))
        self.assertEqual(["MON"], days_fired("*", day_of_month="21"))

    def test_the_minute_the_hour_and_the_month_must_match(self):
        self.assertFalse(check_if_should_fire_cron("17 17 * * *", now=SUNDAY))
        self.assertFalse(check_if_should_fire_cron("16 18 * * *", now=SUNDAY))
        self.assertFalse(check_if_should_fire_cron("16 17 * 11 *", now=SUNDAY))
        self.assertTrue(check_if_should_fire_cron("*/4 17 * 12 *", now=SUNDAY))


if __name__ == "__main__":
    unittest.main()
