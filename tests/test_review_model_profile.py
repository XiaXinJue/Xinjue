"""复核模式与普通调用配置隔离，避免意外改变主Agent。"""
import unittest
from unittest.mock import Mock, patch
from src.xinjue.models import openai_chat


class ReviewModelProfileTests(unittest.TestCase):
    def test_only_reviewer_enables_reasoning_and_json_mode(self):
        choice = Mock(message=Mock(), finish_reason='stop')
        api_response = Mock(choices=[choice], usage=None, model='test')
        client = Mock()
        client.chat.completions.create.return_value = api_response
        with patch.object(openai_chat, 'OpenAI', return_value=client), patch.object(openai_chat, 'get_api_key', return_value='test-key'):
            openai_chat.chat([], [], max_output_tokens=2048)
            normal = client.chat.completions.create.call_args.kwargs
            self.assertEqual(normal['extra_body']['thinking']['type'], 'disabled')
            self.assertNotIn('response_format', normal)
            openai_chat.review_chat([], [], max_output_tokens=8192, thinking=True)
            review = client.chat.completions.create.call_args.kwargs
            self.assertEqual(review['extra_body']['thinking']['type'], 'enabled')
            self.assertEqual(review['reasoning_effort'], 'low')
            self.assertEqual(review['response_format'], {'type':'json_object'})
            self.assertEqual(review['max_tokens'], 8192)
            self.assertNotIn('tools', review)
            openai_chat.review_chat([], [], max_output_tokens=4096)
            bounded = client.chat.completions.create.call_args.kwargs
            self.assertEqual(bounded['extra_body']['thinking']['type'], 'disabled')
            self.assertEqual(bounded['response_format'], {'type':'json_object'})
