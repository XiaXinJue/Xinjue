"""独立环境的本地推理进程，stdin/stdout仅使用JSON行，无HTTP端口。"""
import contextlib
import json
import sys


def main():
    # 作为脚本运行时，避免同目录profile.py遮蔽标准库profile。
    sys.path.pop(0)
    import torch
    from sentence_transformers import SentenceTransformer
    with contextlib.redirect_stdout(sys.stderr):
        device='cuda' if torch.cuda.is_available() else 'cpu'
        model=SentenceTransformer(sys.argv[1],device=device,local_files_only=True,trust_remote_code=False)
        model.max_seq_length=8192
        if device=='cuda': model.half()
    for line in sys.stdin:
        try:
            texts=json.loads(line)
            lengths=[len(model.tokenizer(t,add_special_tokens=True)['input_ids']) for t in texts]
            if any(n>8192 for n in lengths): raise ValueError('文本超过8192 tokens')
            with contextlib.redirect_stdout(sys.stderr):
                vectors=model.encode(texts,batch_size=2,normalize_embeddings=True,show_progress_bar=False).tolist()
            print(json.dumps({'vectors':vectors,'tokens':sum(lengths),'device':device}),flush=True)
        except Exception as exc:
            print(json.dumps({'error':type(exc).__name__}),flush=True)


if __name__=='__main__': main()
