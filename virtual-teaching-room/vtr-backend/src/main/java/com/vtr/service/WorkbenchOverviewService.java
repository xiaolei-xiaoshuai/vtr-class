package com.vtr.service;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.vtr.common.exception.BusinessException;
import com.vtr.vo.WorkbenchClassVO;
import com.vtr.vo.WorkbenchStudentVO;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * 工作台「班级全景」只读视图：课表 / 值日 / 座位 / 成绩 / 作业 / 档案。
 *
 * <p>这些数据目前只存在 {@code state_json} 里，没有独立表。这里按需解析，
 * 产出给智能体用的扁平结构，<b>不写库、不改数据</b>。想改这些业务，仍然要去工作台页面操作。</p>
 */
@Service
@RequiredArgsConstructor
@Slf4j
public class WorkbenchOverviewService {

    private static final String[] WEEK_NAMES = {"周一", "周二", "周三", "周四", "周五", "周六", "周日"};

    private final WorkbenchClassService classService;
    private final WorkbenchStateService stateService;
    private final ObjectMapper objectMapper;

    @Transactional
    public Map<String, Object> overview(Long teacherId, String classRef) {
        WorkbenchClassVO cls = resolveClass(teacherId, classRef);
        List<WorkbenchStudentVO> students = classService.listStudents(teacherId, cls.getStateId());

        Map<String, String> nameById = new LinkedHashMap<>();
        Set<String> ids = new HashSet<>();
        for (WorkbenchStudentVO s : students) {
            nameById.put(s.getStateId(), s.getName());
            ids.add(s.getStateId());
        }

        JsonNode root = readState(teacherId);
        JsonNode classNode = findClass(root, cls.getStateId());

        Map<String, Object> out = new LinkedHashMap<>();
        out.put("class", classInfo(cls, students.size()));
        out.put("timetable", timetable(root, cls.getStateId()));
        out.put("duty", duty(root, cls.getStateId(), nameById));
        out.put("seats", seats(classNode, nameById));
        out.put("exams", exams(root, cls.getStateId(), ids, nameById));
        out.put("homework", homework(root, cls.getStateId(), ids));
        out.put("archive", archive(root, ids, nameById));
        return out;
    }

    // ------------------------------------------------------------------
    // 各业务域
    // ------------------------------------------------------------------

    private Map<String, Object> classInfo(WorkbenchClassVO cls, int studentCount) {
        Map<String, Object> info = new LinkedHashMap<>();
        info.put("id", cls.getStateId());
        info.put("name", cls.getName());
        info.put("room", cls.getRoom());
        info.put("headTeacher", Boolean.TRUE.equals(cls.getHeadTeacher()));
        info.put("studentCount", studentCount);
        return info;
    }

    /** 每周固定课表：{@code tt["<day>|<periodId>"] = {cid, kind, room}}。只取本班的课。 */
    private List<Map<String, Object>> timetable(JsonNode root, String classId) {
        Map<String, JsonNode> periodById = new HashMap<>();
        for (JsonNode p : root.path("settings").path("periods")) {
            periodById.put(p.path("id").asText(""), p);
        }

        List<Map<String, Object>> rows = new ArrayList<>();
        JsonNode tt = root.path("tt");
        tt.fields().forEachRemaining(entry -> {
            JsonNode slot = entry.getValue();
            if (!slot.isObject() || !classId.equals(slot.path("cid").asText(""))) {
                return;
            }
            String[] key = entry.getKey().split("\\|", 2);
            if (key.length != 2) {
                return;
            }
            Integer day = parseInt(key[0]);
            if (day == null) {
                return;
            }
            JsonNode period = periodById.get(key[1]);
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("day", day);
            row.put("dayLabel", day >= 1 && day <= 7 ? WEEK_NAMES[day - 1] : "第" + day + "天");
            row.put("period", period == null ? periodLabel(key[1]) : period.path("name").asText(periodLabel(key[1])));
            row.put("start", period == null ? "" : period.path("start").asText(""));
            row.put("end", period == null ? "" : period.path("end").asText(""));
            row.put("kind", slot.path("kind").asText("正课"));
            row.put("room", slot.path("room").asText(""));
            rows.add(row);
        });
        rows.sort(Comparator
                .comparing((Map<String, Object> r) -> (Integer) r.get("day"))
                .thenComparing((Map<String, Object> r) -> String.valueOf(r.get("start"))));
        return rows;
    }

    /** 值日：{@code duty[classId]["1".."7"] = [studentId...]}，按星期几固定，不是按日期。 */
    private List<Map<String, Object>> duty(JsonNode root, String classId, Map<String, String> nameById) {
        List<Map<String, Object>> rows = new ArrayList<>();
        JsonNode node = root.path("duty").path(classId);
        for (int day = 1; day <= 7; day++) {
            JsonNode arr = node.path(String.valueOf(day));
            if (!arr.isArray() || arr.size() == 0) {
                continue;
            }
            List<String> names = new ArrayList<>();
            for (JsonNode sid : arr) {
                String name = nameById.get(sid.asText(""));
                if (name != null && !names.contains(name)) {
                    names.add(name);
                }
            }
            if (names.isEmpty()) {
                continue;
            }
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("day", day);
            row.put("dayLabel", WEEK_NAMES[day - 1]);
            row.put("students", names);
            rows.add(row);
        }
        return rows;
    }

    /** 座位：{@code class.seats[studentId] = 座位键}（如 L0 / R0）。 */
    private List<Map<String, Object>> seats(JsonNode classNode, Map<String, String> nameById) {
        List<Map<String, Object>> rows = new ArrayList<>();
        classNode.path("seats").fields().forEachRemaining(entry -> {
            String name = nameById.get(entry.getKey());
            if (name == null) {
                return;
            }
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("student", name);
            row.put("seat", entry.getValue().asText(""));
            rows.add(row);
        });
        if (rows.isEmpty()) {
            return rows;
        }
        Set<String> seated = new HashSet<>();
        for (Map<String, Object> r : rows) {
            seated.add(String.valueOf(r.get("student")));
        }
        for (String name : nameById.values()) {
            if (!seated.contains(name)) {
                Map<String, Object> row = new LinkedHashMap<>();
                row.put("student", name);
                row.put("seat", "");
                rows.add(row);
            }
        }
        rows.sort(Comparator.comparing(r -> String.valueOf(r.get("student"))));
        return rows;
    }

    /** 成绩：只读汇总。{@code exams[].scores[studentId][partName] = 分数}。 */
    private List<Map<String, Object>> exams(JsonNode root, String classId, Set<String> studentIds,
                                            Map<String, String> nameById) {
        List<Map<String, Object>> rows = new ArrayList<>();
        for (JsonNode exam : root.path("exams")) {
            if (!containsText(exam.path("cids"), classId)) {
                continue;
            }
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("name", exam.path("name").asText("未命名考试"));
            row.put("date", exam.path("date").asText(""));

            JsonNode parts = exam.path("parts");
            List<String> partNames = new ArrayList<>();
            double full = 0;
            for (JsonNode p : parts) {
                String pn = p.path("name").asText("");
                if (!pn.isEmpty()) {
                    partNames.add(pn);
                    full += p.path("full").asDouble(100);
                }
            }
            if (full <= 0) {
                full = 100;
            }
            row.put("full", round(full));
            row.put("parts", partNames);

            JsonNode scores = exam.path("scores");
            List<Double> rates = new ArrayList<>();
            List<Map<String, Object>> absent = new ArrayList<>();
            for (String sid : studentIds) {
                JsonNode rowNode = scores.path(sid);
                double got = 0;
                boolean any = false;
                for (JsonNode p : parts) {
                    JsonNode v = rowNode.path(p.path("name").asText(""));
                    if (v.isNumber()) {
                        got += v.asDouble();
                        any = true;
                    }
                }
                if (any) {
                    rates.add(got / full * 100);
                } else {
                    Map<String, Object> a = new LinkedHashMap<>();
                    a.put("student", nameById.getOrDefault(sid, sid));
                    absent.add(a);
                }
            }
            row.put("count", rates.size());
            row.put("avgRate", rates.isEmpty() ? null : round(avg(rates)));
            row.put("maxRate", rates.isEmpty() ? null : round(max(rates)));
            row.put("minRate", rates.isEmpty() ? null : round(min(rates)));
            row.put("missing", absent);
            rows.add(row);
        }
        rows.sort(Comparator.comparing(r -> String.valueOf(r.get("date"))));
        return rows;
    }

    /** 作业：{@code hw[].st[studentId] = ok|good|redo|miss}。 */
    private List<Map<String, Object>> homework(JsonNode root, String classId, Set<String> studentIds) {
        List<Map<String, Object>> rows = new ArrayList<>();
        for (JsonNode hw : root.path("hw")) {
            if (!classId.equals(hw.path("cid").asText(""))) {
                continue;
            }
            JsonNode st = hw.path("st");
            int good = 0, miss = 0, redo = 0, none = 0;
            for (String sid : studentIds) {
                JsonNode v = st.path(sid);
                if (!v.isTextual()) {
                    none++;
                } else if ("miss".equals(v.asText())) {
                    miss++;
                } else if ("redo".equals(v.asText())) {
                    redo++;
                } else {
                    good++;
                }
            }
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("title", hw.path("title").asText("作业"));
            row.put("date", hw.path("date").asText(""));
            row.put("done", good);
            row.put("redo", redo);
            row.put("miss", miss);
            row.put("none", none);
            row.put("total", studentIds.size());
            rows.add(row);
        }
        rows.sort(Comparator.comparing(r -> String.valueOf(r.get("date"))));
        return rows;
    }

    /** 档案：成长记录 / 考勤 / 积分，按人汇总条数。 */
    private Map<String, Object> archive(JsonNode root, Set<String> studentIds, Map<String, String> nameById) {
        Map<String, int[]> perStudent = new LinkedHashMap<>();
        for (String sid : studentIds) {
            perStudent.put(sid, new int[]{0, 0, 0});
        }

        for (JsonNode r : root.path("records")) {
            String sid = r.path("sid").asText("");
            int[] c = perStudent.get(sid);
            if (c != null) {
                c[0]++;
            }
        }
        root.path("attendance").fields().forEachRemaining(day -> {
            day.getValue().fields().forEachRemaining(entry -> {
                int[] c = perStudent.get(entry.getKey());
                if (c != null) {
                    c[1]++;
                }
            });
        });
        for (JsonNode p : root.path("points")) {
            int[] c = perStudent.get(p.path("sid").asText(""));
            if (c != null) {
                c[2] += p.path("d").asInt(0);
            }
        }

        List<Map<String, Object>> rows = new ArrayList<>();
        for (Map.Entry<String, int[]> e : perStudent.entrySet()) {
            Map<String, Object> row = new LinkedHashMap<>();
            row.put("student", nameById.getOrDefault(e.getKey(), e.getKey()));
            row.put("records", e.getValue()[0]);
            row.put("attendanceDays", e.getValue()[1]);
            row.put("points", e.getValue()[2]);
            rows.add(row);
        }
        rows.sort(Comparator.comparing(r -> String.valueOf(r.get("student"))));

        Map<String, Object> out = new LinkedHashMap<>();
        out.put("students", rows);
        out.put("recordTotal", rows.stream().mapToInt(r -> (Integer) r.get("records")).sum());
        return out;
    }

    // ------------------------------------------------------------------
    // 工具
    // ------------------------------------------------------------------

    private WorkbenchClassVO resolveClass(Long teacherId, String ref) {
        String key = ref == null ? "" : ref.trim();
        if (key.isEmpty()) {
            throw new BusinessException(400, "缺少班级 id");
        }
        List<WorkbenchClassVO> classes = classService.listClasses(teacherId);
        for (WorkbenchClassVO c : classes) {
            if (key.equals(c.getStateId()) || key.equals(String.valueOf(c.getId())) || key.equals(c.getName())) {
                return c;
            }
        }
        throw new BusinessException(404, "工作台里没有这个班级");
    }

    private JsonNode readState(Long teacherId) {
        String json = stateService.rawStateJson(teacherId);
        if (json == null || json.isBlank()) {
            return objectMapper.createObjectNode();
        }
        try {
            JsonNode root = objectMapper.readTree(json);
            return root == null ? objectMapper.createObjectNode() : root;
        } catch (Exception e) {
            log.warn("工作台 state_json 解析失败，返回空视图：teacherId={}", teacherId);
            return objectMapper.createObjectNode();
        }
    }

    private JsonNode findClass(JsonNode root, String classId) {
        for (JsonNode node : root.path("classes")) {
            if (classId.equals(node.path("id").asText(""))) {
                return node;
            }
        }
        return objectMapper.createObjectNode();
    }

    private boolean containsText(JsonNode arr, String value) {
        if (!arr.isArray()) {
            return false;
        }
        for (JsonNode n : arr) {
            if (value.equals(n.asText(""))) {
                return true;
            }
        }
        return false;
    }

    /** 课表槽位里的 periodId 找不到对应节次时，至少把 p0/p1 显示成「第1节 / 第2节」。 */
    private static String periodLabel(String periodId) {
        if (periodId != null && periodId.length() > 1 && (periodId.charAt(0) == 'p' || periodId.charAt(0) == 'P')) {
            Integer index = parseInt(periodId.substring(1));
            if (index != null) {
                return "第" + (index + 1) + "节";
            }
        }
        return periodId == null ? "" : periodId;
    }

    private static Integer parseInt(String text) {
        try {
            return Integer.valueOf(text);
        } catch (NumberFormatException e) {
            return null;
        }
    }

    private static double avg(List<Double> values) {
        double sum = 0;
        for (double v : values) {
            sum += v;
        }
        return sum / values.size();
    }

    private static double max(List<Double> values) {
        double m = Double.NEGATIVE_INFINITY;
        for (double v : values) {
            m = Math.max(m, v);
        }
        return m;
    }

    private static double min(List<Double> values) {
        double m = Double.POSITIVE_INFINITY;
        for (double v : values) {
            m = Math.min(m, v);
        }
        return m;
    }

    private static double round(double v) {
        return Math.round(v * 10) / 10.0;
    }
}
