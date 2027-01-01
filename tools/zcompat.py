"""파이썬 3.14+ 는 표준 라이브러리 compression.zstd 를, 그보다 낮으면 zstandard 패키지를 쓴다."""
try:
    from compression import zstd
except ImportError:
    import zstandard
    class _Z:
        @staticmethod
        def compress(data, level=3): return zstandard.ZstdCompressor(level=level).compress(data)
        @staticmethod
        def decompress(data): return zstandard.ZstdDecompressor().decompress(data)
    zstd = _Z()
