import unittest

from app.routing.router import extract_class_write_request
from app.tools.registry import ToolError, get_tool, load_tools


class ClassImportYamlTest(unittest.TestCase):
    def test_no_import_roster_tool(self) -> None:
        """后端 ClassroomController 不收文件，class.import_roster 必须删掉。"""
        load_tools()
        with self.assertRaises(ToolError):
            get_tool("class.import_roster")

    def test_add_students_accepts_numbers(self) -> None:
        load_tools()
        tool = get_tool("class.add_students")
        self.assertIn("studentNumbers", tool.body)

    def test_yaml_no_class_import(self) -> None:
        load_tools()
        with self.assertRaises(ToolError):
            get_tool("class.import")


class ClassImportRouteTest(unittest.TestCase):
    def test_file_import_asks_for_numbers(self) -> None:
        """「把花名册导入 X 班」不再假装能传文件，反问学号。"""
        result = extract_class_write_request("把花名册导入高一（1）班")
        self.assertIsNotNone(result)
        self.assertEqual(result.get("kind"), "clarify")
        self.assertIn("学号", result.get("reply", ""))

    def test_import_by_numbers_routes_to_add_students(self) -> None:
        result = extract_class_write_request("把学号 2024001、2024002 导入高一（1）班")
        self.assertIsNotNone(result)
        self.assertEqual(result.get("tool"), "class.add_students")
        self.assertEqual(result.get("args", {}).get("className"), "高一（1） 班")
        self.assertEqual(result.get("args", {}).get("studentNumbers"), ["2024001", "2024002"])

    def test_import_with_course_and_numbers(self) -> None:
        result = extract_class_write_request("把学号 2024001 导入《物理》的 1 班")
        self.assertIsNotNone(result)
        self.assertEqual(result.get("tool"), "class.add_students")
        self.assertEqual(result.get("args", {}).get("courseName"), "物理")
        self.assertEqual(result.get("args", {}).get("studentNumbers"), ["2024001"])

    def test_import_missing_class_name(self) -> None:
        result = extract_class_write_request("把名单导入教学班")
        self.assertIsNotNone(result)
        self.assertEqual(result.get("kind"), "clarify")
        self.assertIn("教学班", result.get("reply", ""))


if __name__ == "__main__":
    unittest.main()
