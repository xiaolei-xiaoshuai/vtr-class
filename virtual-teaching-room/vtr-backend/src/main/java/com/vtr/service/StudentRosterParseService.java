package com.vtr.service;

import lombok.Data;
import lombok.extern.slf4j.Slf4j;
import org.apache.poi.ss.usermodel.Cell;
import org.apache.poi.ss.usermodel.DataFormatter;
import org.apache.poi.ss.usermodel.Row;
import org.apache.poi.ss.usermodel.Sheet;
import org.apache.poi.ss.usermodel.Workbook;
import org.apache.poi.ss.usermodel.WorkbookFactory;
import org.springframework.stereotype.Service;
import org.springframework.web.multipart.MultipartFile;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/**
 * 教学班名单文件解析（CSV / TXT / XLSX / XLS）。
 *
 * <p>只解析、不写库：返回学号 + 姓名，由调用方决定是否批量加进教学班。
 * 识别表头「学号 / studentNumber / 学号」与「姓名 / name / 学生姓名」；
 * 没表头时第一列当学号、第二列当姓名。跳过没有学号的行并去重。</p>
 */
@Slf4j
@Service
public class StudentRosterParseService {

    @Data
    public static class Item {
        private String studentNumber;
        private String name;
    }

    @Data
    public static class Result {
        private int total;
        private int skipped;
        private List<Item> students = new ArrayList<>();
    }

    public Result parse(MultipartFile file) {
        if (file == null || file.isEmpty()) {
            throw new IllegalArgumentException("名单文件为空");
        }
        String name = file.getOriginalFilename() == null ? "" : file.getOriginalFilename().toLowerCase(Locale.ROOT);
        try {
            if (name.endsWith(".xlsx") || name.endsWith(".xls")) {
                return parseExcel(file.getInputStream());
            }
            return parseDelimited(file.getInputStream());
        } catch (IllegalArgumentException e) {
            throw e;
        } catch (Exception e) {
            log.warn("名单文件解析失败: {}", name, e);
            throw new IllegalArgumentException("名单文件解析失败，请确认是 CSV / Excel 格式");
        }
    }

    private Result parseDelimited(InputStream in) throws Exception {
        List<List<String>> rows = new ArrayList<>();
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8))) {
            String line;
            while ((line = reader.readLine()) != null) {
                if (line.isBlank()) continue;
                String[] parts = line.split("[,，\t;；]");
                List<String> row = new ArrayList<>();
                for (String part : parts) row.add(part.trim().replace("\"", ""));
                rows.add(row);
            }
        }
        return rowsToResult(rows);
    }

    private Result parseExcel(InputStream in) throws Exception {
        List<List<String>> rows = new ArrayList<>();
        DataFormatter formatter = new DataFormatter();
        try (Workbook workbook = WorkbookFactory.create(in)) {
            Sheet sheet = workbook.getSheetAt(0);
            for (Row row : sheet) {
                if (row == null) continue;
                List<String> values = new ArrayList<>();
                for (int i = 0; i < row.getLastCellNum(); i++) {
                    Cell cell = row.getCell(i);
                    values.add(cell == null ? "" : formatter.formatCellValue(cell).trim());
                }
                if (values.stream().anyMatch(v -> !v.isEmpty())) rows.add(values);
            }
        }
        return rowsToResult(rows);
    }

    private Result rowsToResult(List<List<String>> rows) {
        Result result = new Result();
        Set<String> seen = new LinkedHashSet<>();
        int start = 0;
        int numberCol = 0;
        int nameCol = 1;
        if (!rows.isEmpty()) {
            List<String> head = rows.get(0);
            for (int i = 0; i < head.size(); i++) {
                String cell = head.get(i);
                if (isNumberHeader(cell)) numberCol = i;
                else if (isNameHeader(cell)) nameCol = i;
            }
            if (isNumberHeader(head.get(Math.min(numberCol, head.size() - 1)))
                    || isNameHeader(head.get(Math.min(nameCol, head.size() - 1)))) {
                start = 1;
            }
        }
        for (int i = start; i < rows.size(); i++) {
            List<String> row = rows.get(i);
            String number = cell(row, numberCol).replaceAll("\\s+", "");
            if (number.isEmpty() || !seen.add(number)) {
                result.setSkipped(result.getSkipped() + 1);
                continue;
            }
            Item item = new Item();
            item.setStudentNumber(number);
            item.setName(cell(row, nameCol));
            result.getStudents().add(item);
            result.setTotal(result.getTotal() + 1);
        }
        return result;
    }

    private static String cell(List<String> row, int index) {
        return index >= 0 && index < row.size() ? row.get(index).trim() : "";
    }

    private static boolean isNumberHeader(String value) {
        String v = value.toLowerCase(Locale.ROOT).replaceAll("\\s+", "");
        return v.contains("学号") || v.contains("studentnumber") || v.contains("studentid") || v.equals("id");
    }

    private static boolean isNameHeader(String value) {
        String v = value.toLowerCase(Locale.ROOT).replaceAll("\\s+", "");
        return v.contains("姓名") || v.contains("name") || v.contains("学生名字");
    }
}
