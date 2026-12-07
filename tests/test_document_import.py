import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock
from src.xinjue.application.document_import import import_document
from src.xinjue.application.semantic_index import save_index, load_retriever


class DocumentImportTests(TestCase):
    def test_import_reuse_index_and_source_change(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp); source=root/'sample.pdf'; source.write_bytes(b'fixture')
            library=root/'library'; index=root/'index.json'
            ocr=Mock(); ocr.extract.return_value=[{'index':0,'text':'验收必须双人签字。'+'长'*2400,'finish_reason':'stop'}]
            first=import_document(source,library,index,ocr=ocr)
            self.assertIn('页 1',Path(first['path']).read_text(encoding='utf-8'))
            self.assertTrue(import_document(source,library,index,ocr=ocr)['cached'])
            self.assertEqual(ocr.extract.call_count,1)
            embedder=Mock(identity='test',calls=0,input_tokens=0)
            embedder.embed.side_effect=lambda texts:[[1.0,0.0] for _ in texts]
            save_index(library,index,embedder=embedder)
            retriever=load_retriever(library,index,embedder=embedder)
            result=retriever.search(library,['审批'])
            self.assertEqual(result['matches'][0]['original_path'],str(source))
            calls=embedder.embed.call_count
            source.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError,'原文件'):
                retriever.search(library,['审批'])
            self.assertEqual(embedder.embed.call_count,calls)
            import_document(source,library,index,ocr=ocr)
            self.assertEqual(json.loads(index.read_text())['version'],'rebuild_required')
            save_index(library,index,embedder=embedder)

    def test_ocr_error_response_and_partial_pages(self):
        import os
        import httpx2
        from unittest.mock import patch
        from src.xinjue.models.document_ocr import DeepSeekOCR
        from src.xinjue.models.profile import ModelProfile
        with patch.dict(os.environ,{'DEEPSEEK_API_KEY':'test'}):
            client=Mock(); ocr=DeepSeekOCR(ModelProfile(),client=client)
            response=Mock(); client.post.return_value=response
            response.json.return_value={'error':{'message':'timeout'}}
            with self.assertRaises(ValueError): ocr.extract(Mock(name='sample.pdf'))
            response.json.return_value={'page_count':1,'pages':[{'index':0,'text':'partial','finish_reason':'length'}]}
            self.assertEqual(ocr.extract(Mock())[0]['finish_reason'], 'length')
            response.json.return_value['pages'][0]['index'] = 2
            with self.assertRaises(ValueError): ocr.extract(Mock())

    def test_partial_import_exposes_missing_pages_even_on_search_miss(self):
        from src.xinjue.tools.registry import create_registry
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "sample.docx"
            source.write_bytes(b"fixture")
            library = root / "library"
            ocr = Mock()
            pages = [{"index": 0, "text": "收入100元", "finish_reason": "stop"},
                     {"index": 1, "text": "未完成的片段", "finish_reason": "length"}]
            ocr.extract.return_value = pages
            result = import_document(source, library, root / "index.json", ocr=ocr)
            self.assertEqual(result["missing_pages"], [2])
            registry = create_registry(library, root / "reports")
            search = registry["search_documents"]["handler"]
            self.assertTrue(search(["收入"])["matches"])
            miss = search(["诉讼"])
            self.assertFalse(miss["matches"])
            name = Path(result["path"]).name
            self.assertIn("2", miss["coverage_gaps"][name])
            self.assertIn("coverage_gap", registry["read_file"]["handler"](name, start_line=2))
            pages[0]["finish_reason"] = "length"
            pages[1].update(text="无诉讼", finish_reason="stop")
            with self.assertRaisesRegex(ValueError, "新增缺页"):
                import_document(source, library, root / "index.json", ocr=ocr)
            self.assertTrue(search(["收入"])["matches"])
            pages[0]["finish_reason"] = "stop"
            retry = import_document(source, library, root / "index.json", ocr=ocr)
            self.assertFalse(retry["missing_pages"])
            self.assertNotIn("coverage_gaps", search(["诉讼"]))

    def test_pdf_region_resume_after_process_exit(self):
        import subprocess
        import sys
        from PIL import Image, ImageDraw

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = Image.new("RGB", (200, 400), "white")
            draw = ImageDraw.Draw(image)
            for y in (50, 150, 250, 350):
                draw.rectangle((30, y, 80, y + 5), fill="black")
            image.save(root / "scan.pdf")
            worker = """
import os, sys
from pathlib import Path
from src.xinjue.application.document_import import import_document
root = Path(sys.argv[1])
phase = int(sys.argv[2])
calls = []
class OCR:
    def extract(self, stream):
        calls.append(Path(stream.name).name)
        with (root / f"calls-{phase}").open("a") as f:
            print(calls[-1], file=f)
        if phase == 1:
            if len(calls) == 5:
                os._exit(17)
            status, body = [('length','partial'), ('stop','upper'),
                            ('length','partial lower'), ('stop','lower A')][len(calls)-1]
        else:
            status, body = 'stop', 'lower B'
        return [dict(index=0, finish_reason=status, text=body)]
import_document(root/'scan.pdf',root/'library',root/'index',ocr=OCR())
"""
            def execute(phase):
                return subprocess.run([sys.executable, "-c", worker, tmp, str(phase)],
                                      capture_output=True, text=True)
            first = execute(1)
            self.assertEqual(first.returncode, 17, first.stderr)
            restarted = execute(2)
            self.assertEqual(restarted.returncode, 0, restarted.stderr)
            before = (root/"calls-1").read_text().splitlines()
            after = (root/"calls-2").read_text().splitlines()
            self.assertEqual(after, before[-1:])
            text = next((root/"library").glob("*.md")).read_text("utf8")
            self.assertEqual([line.split("] ", 1)[1] for line in text.splitlines()],
                             ["upper", "lower A", "lower B"])
