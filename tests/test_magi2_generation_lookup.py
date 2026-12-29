import unittest
from unittest.mock import Mock, call

import httpx
from fastapi import HTTPException

from app.services.magi2_generation_lookup import read_magi2_generation


class Magi2LookupTest(unittest.IsolatedAsyncioTestCase):
    async def test_read_recovers_with_same_identity(self):
        for row in (None, {"status": "completed"}):
            with self.subTest(row=row):
                lookup = Mock(side_effect=[httpx.ReadError("read failed"), row])
                self.assertIs(await read_magi2_generation(lookup, 42, "synthetic"), row)
                self.assertEqual(lookup.call_args_list, [call(42, "synthetic")] * 2)

    async def test_three_read_errors_return_unavailable(self):
        lookup = Mock(side_effect=httpx.ReadError("read failed"))
        with self.assertRaises(HTTPException) as error:
            await read_magi2_generation(lookup, 42, "synthetic")
        self.assertEqual(error.exception.status_code, 503)
        self.assertEqual(lookup.call_args_list, [call(42, "synthetic")] * 3)

    async def test_other_errors_propagate_immediately(self):
        lookup = Mock(side_effect=ValueError("invalid data"))
        with self.assertRaises(ValueError):
            await read_magi2_generation(lookup, 42, "synthetic")
        lookup.assert_called_once_with(42, "synthetic")
