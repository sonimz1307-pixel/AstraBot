import unittest
from unittest.mock import AsyncMock, patch

from app.services import tbank_chat as chat


class ChatConfirmationTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_card_is_bound_before_link_and_edited_once_after_credit(self):
        order = {"id": "test-order", "user_id": 990, "tokens": 5}
        store = {}
        redis = AsyncMock()
        redis.set.side_effect = lambda key, value, **kw: store.update({key: value})
        redis.get.side_effect = store.get
        redis.delete.side_effect = store.pop
        edits = []

        async def edit(chat_id, message_id, text, buttons, **kwargs):
            self.assertEqual(list(store.values()), ["42:73"])
            edits.append((chat_id, message_id, text, buttons))

        with patch.object(chat, "get_redis", new=AsyncMock(return_value=redis)), \
                patch.object(chat, "_edit", side_effect=edit), \
                patch.object(chat, "_credited_balance", return_value=355) as balance:
            button = [[{"text": "Оплатить 65₽", "url": "https://pay.tbank-online.com/example"}]]
            await chat.attach_button("tb-test-order", 42, 73, "Оплата", button)
            await chat.confirm_if_registered(order)
            await chat.confirm_if_registered(order)
            balance.assert_called_once_with(990)
        self.assertEqual(edits, [(42, 73, "Оплата", button),
                                 (42, 73, "✅ Зачислено 5 токенов.\nТеперь на балансе 355 токенов.", [])])

    async def test_unavailable_store_never_exposes_link(self):
        with patch.object(chat, "get_redis", side_effect=TimeoutError()), patch.object(chat, "_edit") as edit:
            with self.assertRaises(RuntimeError):
                await chat.attach_button("tb-test", 42, 73, "Оплата", [])
            edit.assert_not_awaited()
