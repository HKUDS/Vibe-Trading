"""Run with the embedded Python after packaging to check installed API bytecode."""

import importlib.machinery
import importlib.util
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest


class _CountingLoader(importlib.machinery.SourceFileLoader):
    compilations = 0

    def source_to_code(self, *args, **kwargs):
        """Count recompilations while exercising the real Python loader."""
        self.compilations += 1
        return super().source_to_code(*args, **kwargs)


class InstalledBytecodeTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "Mac staging only")
    def test_deferred_models_keep_validation(self):
        """Exercise both sides of the packaged FastAPI compatibility guard."""
        from fastapi._compat.shared import is_pydantic_v1_model_class, is_pydantic_v1_model_instance
        from fastapi.openapi.models import OpenAPI
        from pydantic import ValidationError

        self.assertFalse(OpenAPI.__pydantic_complete__)
        self.assertFalse(is_pydantic_v1_model_class(OpenAPI))
        self.assertFalse(is_pydantic_v1_model_instance(1))
        self.assertNotIn("pydantic.v1", sys.modules)
        with self.assertRaises(ValidationError):
            OpenAPI.model_validate({"info": {}})
        model = OpenAPI(openapi="3.1.0", info={"title": "Test", "version": "1"})
        self.assertEqual(model.info.title, "Test")

        from pydantic.v1 import BaseModel

        class Legacy(BaseModel):
            value: int

        self.assertTrue(is_pydantic_v1_model_class(Legacy))
        self.assertTrue(is_pydantic_v1_model_instance(Legacy(value=1)))

    def test_timestamp_independent_but_source_checked(self):
        """Packaging timestamps may change, but edited source must invalidate the cache."""
        origin = Path(importlib.util.find_spec("api_server").origin)
        self.assertTrue(origin.is_relative_to(Path(sys.base_prefix)))
        installed = Path(importlib.util.cache_from_source(str(origin)))
        with TemporaryDirectory() as directory:
            source = Path(directory) / origin.name
            source.write_bytes(origin.read_bytes())
            cache = Path(importlib.util.cache_from_source(str(source)))
            cache.parent.mkdir()
            cache.write_bytes(installed.read_bytes())
            os.utime(source, (1, 1))
            loader = _CountingLoader("api_server", str(source))
            loader.get_code("api_server")
            self.assertEqual(loader.compilations, 0)
            source.write_bytes(source.read_bytes() + b"\n")
            loader.get_code("api_server")
            self.assertEqual(loader.compilations, 1)


if __name__ == "__main__":
    unittest.main()
