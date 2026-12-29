import unittest
from core.progression import MAX_LEVEL, MILESTONE_ROLES, LEGACY_MILESTONE_NAMES, xp_for_level, advance_level

class ProgressionTests(unittest.TestCase):
    def test_new_milestones_and_existing_curve(self):
        self.assertEqual(MAX_LEVEL,100)
        self.assertEqual(list(MILESTONE_ROLES),[5,*range(10,101,10)])
        self.assertTrue(set(name for name,_ in MILESTONE_ROLES.values()).isdisjoint(LEGACY_MILESTONE_NAMES))
        self.assertEqual(xp_for_level(50),15100)
        self.assertEqual(xp_for_level(1),155)

    def test_existing_50_progress_and_cap(self):
        self.assertEqual(advance_level(50,15100,200),(51,200))
        self.assertEqual(advance_level(50,100,200),(50,300))
        self.assertEqual(advance_level(99,xp_for_level(99)-10,20),(100,xp_for_level(100)))
        self.assertEqual(advance_level(100,55100,200),(100,55100))
