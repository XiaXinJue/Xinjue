import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from src.xinjue.models.local_embeddings import LocalBGE


class LocalEmbeddingTests(TestCase):
    def test_worker_contract_and_no_process_for_invalid_input(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp); python=root/'python.exe'; python.touch()
            (root/'xinjue_revision.txt').write_text('revision')
            backend=LocalBGE(root,python)
            self.addCleanup(backend.close)
            with patch('src.xinjue.models.local_embeddings.subprocess.Popen') as launch:
                with self.assertRaises(ValueError): backend.embed([''])
                launch.assert_not_called()
                process=Mock(); process.stdin=io.StringIO()
                process.stdout=io.StringIO(json.dumps({'vectors':[[1.0]+[0.0]*1023],'tokens':3,'device':'cuda'})+'\n')
                process.poll.return_value=0
                launch.return_value=process
                result=backend.embed(['样品验收'])
                self.assertEqual(len(result[0]),1024)
                self.assertEqual(backend.device,'cuda')
                self.assertEqual(launch.call_args.kwargs['env']['HF_HUB_OFFLINE'],'1')
                self.assertEqual(backend.input_tokens,3)
                backend.close()
