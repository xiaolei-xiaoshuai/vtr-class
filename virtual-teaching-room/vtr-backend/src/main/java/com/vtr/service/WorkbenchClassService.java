package com.vtr.service;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.vtr.common.exception.BusinessException;
import com.vtr.dto.WorkbenchStudentAddDTO;
import com.vtr.dto.WorkbenchTimetableBatchSetDTO;
import com.vtr.entity.WorkbenchClass;
import com.vtr.entity.WorkbenchStudent;
import com.vtr.repository.WorkbenchClassRepository;
import com.vtr.repository.WorkbenchStudentRepository;
import com.vtr.vo.WorkbenchClassVO;
import com.vtr.vo.WorkbenchStudentVO;
import lombok.RequiredArgsConstructor;
import lombok.extern.slf4j.Slf4j;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.ThreadLocalRandom;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 工作台「班级 / 学生」结构化读写。
 *
 * <p>真相源始终是 {@code state_json} 里的 {@code classes[].students[]}；
 * 本服务负责两件事：</p>
 * <ol>
 *   <li>把 state_json 全量同步到镜像表（{@link #syncFromState}），供查询/分页；</li>
 *   <li>结构化写：先改 JSON 片段，再由 {@link WorkbenchStateService#mutateState} 同步镜像表，
 *       这样 UI 刷新就能看见 Agent 做的事。</li>
 * </ol>
 */
@Slf4j
@Service
@RequiredArgsConstructor
public class WorkbenchClassService {

    private static final int MAX_NAME = 60;
    private static final int MAX_STUDENT_NO = 40;
    private static final int MAX_ROOM = 60;
    private static final int MAX_NOTE = 200;
    private static final int MAX_KIND = 20;

    /** 课表里「排某个班」允许的课程类型（前端 CLASS_KINDS）。 */
    private static final List<String> CLASS_KINDS =
            List.of("正课", "早读", "辅导", "晚自习", "课后服务");

    private final WorkbenchClassRepository classRepository;
    private final WorkbenchStudentRepository studentRepository;
    private final WorkbenchStateService stateService;
    private final ObjectMapper objectMapper;

    // ------------------------------------------------------------------
    // 同步 / 回填
    // ------------------------------------------------------------------

    /**
     * 按教师全量重建镜像表（先删后插）。调用方必须在事务里。
     *
     * <p>只有 state_json 里明确存在 {@code classes} 数组时才重建；
     * 字段缺失或 JSON 损坏时直接返回，避免把镜像表误清空。</p>
     */
    @Transactional
    public void syncFromState(Long teacherId, String stateJson) {
        if (teacherId == null || stateJson == null || stateJson.isBlank()) {
            return;
        }
        JsonNode root;
        try {
            root = objectMapper.readTree(stateJson);
        } catch (JsonProcessingException e) {
            log.warn("工作台 state_json 解析失败，跳过镜像同步：teacherId={}", teacherId);
            return;
        }
        if (root == null || !root.isObject() || !root.path("classes").isArray()) {
            return;
        }

        String headTeacherId = root.path("settings").path("hr").asText("");

        // 先删学生再删班级；flush 强制先执行 delete，避免 unique(teacher_id, name)
        // 在 Hibernate「先 insert 后 delete」的排序下被误触发。
        studentRepository.deleteByTeacherId(teacherId);
        studentRepository.flush();
        classRepository.deleteByTeacherId(teacherId);
        classRepository.flush();

        int classIndex = 0;
        java.util.Set<String> seenNames = new java.util.HashSet<>();
        for (JsonNode classNode : root.path("classes")) {
            if (!classNode.isObject()) {
                continue;
            }
            String name = truncate(text(classNode, "name"), MAX_NAME);
            // 历史数据里理论上不该有重名，但镜像表有唯一约束：重复的直接跳过，别让整份保存失败。
            if (name.isEmpty() || !seenNames.add(name)) {
                continue;
            }
            String stateId = truncate(text(classNode, "id"), 64);
            WorkbenchClass entity = WorkbenchClass.builder()
                    .teacherId(teacherId)
                    .stateId(stateId)
                    .name(name)
                    .room(truncate(text(classNode, "room"), MAX_NAME))
                    .isHeadTeacher(!headTeacherId.isEmpty() && headTeacherId.equals(stateId))
                    .sortOrder(classIndex++)
                    .build();
            entity = classRepository.save(entity);

            int studentIndex = 0;
            JsonNode students = classNode.path("students");
            if (!students.isArray()) {
                continue;
            }
            for (JsonNode student : students) {
                if (!student.isObject()) {
                    continue;
                }
                String studentName = truncate(text(student, "name"), MAX_NAME);
                if (studentName.isEmpty()) {
                    continue;
                }
                studentRepository.save(WorkbenchStudent.builder()
                        .classId(entity.getId())
                        .teacherId(teacherId)
                        .stateId(truncate(text(student, "id"), 64))
                        .name(studentName)
                        .studentNo(truncate(text(student, "no"), MAX_STUDENT_NO))
                        .gender(truncate(text(student, "gender"), 4))
                        .sortOrder(studentIndex++)
                        .build());
            }
        }
    }

    /** 首次访问：镜像表为空但 state_json 里有班级 → 做一次 lazy 回填。 */
    private void backfillIfNeeded(Long teacherId) {
        if (classRepository.countByTeacherId(teacherId) > 0) {
            return;
        }
        String json = stateService.rawStateJson(teacherId);
        if (json == null || json.isBlank()) {
            return;
        }
        try {
            JsonNode classes = objectMapper.readTree(json).path("classes");
            if (classes.isArray() && classes.size() > 0) {
                syncFromState(teacherId, json);
            }
        } catch (JsonProcessingException e) {
            log.warn("工作台 lazy 回填失败：teacherId={}", teacherId);
        }
    }

    // ------------------------------------------------------------------
    // 读
    // ------------------------------------------------------------------

    @Transactional
    public List<WorkbenchClassVO> listClasses(Long teacherId) {
        backfillIfNeeded(teacherId);
        List<WorkbenchClass> classes = classRepository.findByTeacherIdOrderBySortOrderAscIdAsc(teacherId);
        Map<Long, Integer> counts = new HashMap<>();
        for (WorkbenchStudent student : studentRepository
                .findByTeacherIdOrderByClassIdAscSortOrderAscIdAsc(teacherId)) {
            counts.merge(student.getClassId(), 1, Integer::sum);
        }
        List<WorkbenchClassVO> result = new ArrayList<>(classes.size());
        for (WorkbenchClass entity : classes) {
            result.add(toVO(entity, counts.getOrDefault(entity.getId(), 0)));
        }
        return result;
    }

    @Transactional
    public List<WorkbenchStudentVO> listStudents(Long teacherId, String classRef) {
        backfillIfNeeded(teacherId);
        WorkbenchClass entity = requireClass(teacherId, classRef);
        return toStudentVOs(studentRepository.findByClassIdOrderBySortOrderAscIdAsc(entity.getId()));
    }

    // ------------------------------------------------------------------
    // 写：建班 / 改班
    // ------------------------------------------------------------------

    @Transactional
    public WorkbenchClassVO createClass(Long teacherId, String name, String room,
                                        Boolean headTeacher, Integer expectedVersion) {
        String cleanName = requireName(name);
        String cleanRoom = room == null ? "" : room.trim();

        WorkbenchStateService.StateMutation<String> mutation = stateService.mutateState(
                teacherId, expectedVersion, root -> {
                    ArrayNode classes = classesArray(root);
                    ensureUniqueName(classes, cleanName, null);

                    String stateId = newStateId("c");
                    ObjectNode node = objectMapper.createObjectNode();
                    node.put("id", stateId);
                    node.put("name", cleanName);
                    node.put("room", cleanRoom);
                    node.put("color", classes.size() % 10);
                    node.set("students", objectMapper.createArrayNode());
                    node.set("seats", objectMapper.createObjectNode());
                    node.set("layout", objectMapper.createObjectNode());
                    classes.add(node);

                    ObjectNode settings = settings(root);
                    String current = settings.path("cur").asText("");
                    if (current.isEmpty() || findClassNode(classes, current) == null) {
                        settings.put("cur", stateId);
                    }
                    if (Boolean.TRUE.equals(headTeacher)) {
                        settings.put("hr", stateId);
                    }
                    return stateId;
                });

        WorkbenchClass entity = classRepository
                .findByTeacherIdAndStateId(teacherId, mutation.getValue())
                .orElseThrow(() -> new BusinessException(500, "班级已写入工作台，但镜像同步失败，请刷新后重试"));
        return toVO(entity, 0);
    }

    @Transactional
    public WorkbenchClassVO updateClass(Long teacherId, String classRef, String name, String room,
                                        Boolean headTeacher, Integer expectedVersion) {
        WorkbenchClass existing = requireClass(teacherId, classRef);
        String targetName = name == null ? null : requireName(name);
        String targetRoom = room == null ? null : room.trim();

        stateService.mutateState(teacherId, expectedVersion, root -> {
            ArrayNode classes = classesArray(root);
            ObjectNode node = findClassNode(classes, existing.getStateId());
            if (node == null) {
                throw new BusinessException(409, "工作台里的班级已被其他窗口修改，请刷新后再试");
            }
            if (targetName != null) {
                ensureUniqueName(classes, targetName, existing.getStateId());
                node.put("name", targetName);
            }
            if (targetRoom != null) {
                node.put("room", targetRoom);
            }
            if (headTeacher != null) {
                ObjectNode settings = settings(root);
                if (headTeacher) {
                    settings.put("hr", existing.getStateId());
                } else if (existing.getStateId().equals(settings.path("hr").asText(""))) {
                    settings.put("hr", "");
                }
            }
            return null;
        });

        WorkbenchClass refreshed = classRepository
                .findByTeacherIdAndStateId(teacherId, existing.getStateId())
                .orElseThrow(() -> new BusinessException(500, "班级已更新，但镜像同步失败，请刷新后重试"));
        return toVO(refreshed, (int) studentRepository.countByClassId(refreshed.getId()));
    }

    // ------------------------------------------------------------------
    // 写：加学生 / 移除学生
    // ------------------------------------------------------------------

    @Transactional
    public List<WorkbenchStudentVO> addStudents(Long teacherId, String classRef,
                                                List<WorkbenchStudentAddDTO> inputs,
                                                Integer expectedVersion) {
        if (inputs == null || inputs.isEmpty()) {
            throw new BusinessException(400, "请至少提供一名学生");
        }
        WorkbenchClass existing = requireClass(teacherId, classRef);

        List<String> newStateIds = stateService.mutateState(teacherId, expectedVersion, root -> {
            ArrayNode classes = classesArray(root);
            ObjectNode node = findClassNode(classes, existing.getStateId());
            if (node == null) {
                throw new BusinessException(409, "工作台里的班级已被其他窗口修改，请刷新后再试");
            }
            ArrayNode students = ensureArray(node, "students");

            List<String> created = new ArrayList<>();
            for (WorkbenchStudentAddDTO input : inputs) {
                String studentName = truncate(input == null ? "" : input.getName(), MAX_NAME);
                if (studentName.isEmpty()) {
                    throw new BusinessException(400, "学生姓名不能为空");
                }
                String studentNo = truncate(input.getStudentNo(), MAX_STUDENT_NO);
                ensureStudentUnique(students, studentName, studentNo);

                String stateId = newStateId("stu");
                ObjectNode item = objectMapper.createObjectNode();
                item.put("id", stateId);
                item.put("name", studentName);
                item.put("gender", normalizeGender(input.getGender()));
                item.put("no", studentNo);
                item.set("tags", objectMapper.createArrayNode());
                item.put("note", "");
                item.set("comments", objectMapper.createArrayNode());
                students.add(item);
                created.add(stateId);
            }
            return created;
        }).getValue();

        // mutateState 结束时会全量重建镜像表（先删后插），班级的自增主键会变。
        // 这里必须按 stateId 重新取一次，否则用旧的 existing.getId() 查出来的永远是空列表。
        WorkbenchClass refreshed = requireClass(teacherId, existing.getStateId());
        List<WorkbenchStudentVO> result = new ArrayList<>();
        for (WorkbenchStudent student : studentRepository.findByClassIdOrderBySortOrderAscIdAsc(refreshed.getId())) {
            if (newStateIds.contains(student.getStateId())) {
                result.add(toVO(student));
            }
        }
        return result;
    }

    @Transactional
    public WorkbenchStudentVO removeStudent(Long teacherId, String classRef, String studentRef,
                                             Integer expectedVersion) {
        WorkbenchClass existing = requireClass(teacherId, classRef);
        WorkbenchStudent student = requireStudent(existing, studentRef);
        WorkbenchStudentVO removed = toVO(student);

        stateService.mutateState(teacherId, expectedVersion, root -> {
            ArrayNode classes = classesArray(root);
            ObjectNode classNode = findClassNode(classes, existing.getStateId());
            if (classNode == null) {
                throw new BusinessException(409, "工作台里的班级已被其他窗口修改，请刷新后再试");
            }
            ArrayNode students = ensureArray(classNode, "students");
            JsonNode found = null;
            for (JsonNode item : students) {
                if (item.isObject() && student.getStateId().equals(text(item, "id"))) {
                    found = item;
                    break;
                }
            }
            if (found == null) {
                throw new BusinessException(404, "工作台里没有找到这名学生");
            }
            removeFromArray(students, found);
            JsonNode seats = classNode.get("seats");
            if (seats instanceof ObjectNode) {
                ((ObjectNode) seats).remove(student.getStateId());
            }
            return null;
        });
        return removed;
    }

    // ------------------------------------------------------------------
    // 写：课表 / 值日（state_json 片段，走同一套 mutateState）
    // ------------------------------------------------------------------

    /**
     * 排课：把某个班排进周课表的某一格。
     *
     * <p>写入 {@code tt["<day>|<periodId>"] = {cid, kind, room, note}}。
     * 这一格原来排的是别的班 / 别的安排时直接覆盖，和前端「我的课表」编辑一致。</p>
     */
    @Transactional
    public Map<String, Object> setTimetable(Long teacherId, String classRef, Integer day,
                                            String periodRef, String kind, String room,
                                            String note, Integer expectedVersion) {
        WorkbenchClass cls = requireClass(teacherId, classRef);
        int weekday = requireDay(day);
        String cleanKind = normalizeClassKind(kind);
        String cleanRoom = truncate(room, MAX_ROOM);
        String cleanNote = truncate(note, MAX_NOTE);

        WorkbenchStateService.StateMutation<Map<String, Object>> mutation = stateService.mutateState(
                teacherId, expectedVersion, root -> {
                    Period period = resolvePeriod(root, periodRef);
                    ObjectNode tt = object(root, "tt");
                    ObjectNode slot = objectMapper.createObjectNode();
                    slot.put("cid", cls.getStateId());
                    slot.put("kind", cleanKind);
                    slot.put("room", cleanRoom);
                    slot.put("note", cleanNote);
                    tt.set(weekday + "|" + period.id, slot);

                    Map<String, Object> info = new LinkedHashMap<>();
                    info.put("classId", cls.getStateId());
                    info.put("className", cls.getName());
                    info.put("day", weekday);
                    info.put("periodId", period.id);
                    info.put("period", period.name);
                    info.put("kind", cleanKind);
                    info.put("room", cleanRoom);
                    info.put("note", cleanNote);
                    return info;
                });
        Map<String, Object> info = mutation.getValue();
        info.put("version", mutation.getVersion());
        return info;
    }

    /**
     * 整表调课：批量写入一个班一周的课表。
     *
     * <p>一次 mutateState 内覆盖所有 cells；某格原排的是别的班 / 别的安排时直接覆盖，
     * 和前端「我的课表」批量编辑一致。返回本次写入的格数和 version。</p>
     */
    @Transactional
    public Map<String, Object> setTimetableBatch(Long teacherId, String classRef,
                                                 List<WorkbenchTimetableBatchSetDTO.Cell> cells,
                                                 Integer expectedVersion) {
        WorkbenchClass cls = requireClass(teacherId, classRef);
        if (cells == null || cells.isEmpty()) {
            throw new BusinessException(400, "cells 不能为空");
        }

        WorkbenchStateService.StateMutation<Map<String, Object>> mutation = stateService.mutateState(
                teacherId, expectedVersion, root -> {
                    ObjectNode tt = object(root, "tt");
                    List<Map<String, Object>> written = new ArrayList<>();
                    for (WorkbenchTimetableBatchSetDTO.Cell cell : cells) {
                        int weekday = requireDay(cell.getDay());
                        Period period = resolvePeriod(root, cell.getPeriod());
                        String cleanKind = normalizeClassKind(cell.getKind());
                        String cleanRoom = truncate(cell.getRoom(), MAX_ROOM);
                        String cleanNote = truncate(cell.getNote(), MAX_NOTE);
                        ObjectNode slot = objectMapper.createObjectNode();
                        slot.put("cid", cls.getStateId());
                        slot.put("kind", cleanKind);
                        slot.put("room", cleanRoom);
                        slot.put("note", cleanNote);
                        tt.set(weekday + "|" + period.id, slot);

                        Map<String, Object> info = new LinkedHashMap<>();
                        info.put("day", weekday);
                        info.put("periodId", period.id);
                        info.put("period", period.name);
                        info.put("kind", cleanKind);
                        info.put("room", cleanRoom);
                        info.put("note", cleanNote);
                        written.add(info);
                    }

                    Map<String, Object> info = new LinkedHashMap<>();
                    info.put("classId", cls.getStateId());
                    info.put("className", cls.getName());
                    info.put("count", written.size());
                    info.put("cells", written);
                    return info;
                });
        Map<String, Object> info = mutation.getValue();
        info.put("version", mutation.getVersion());
        return info;
    }

    /**
     * 取消排课：只删除「这个班」在某一格的课；这一格是别的班 / 其他安排时拒绝，避免误删。
     */
    @Transactional
    public Map<String, Object> removeTimetable(Long teacherId, String classRef, Integer day,
                                               String periodRef, Integer expectedVersion) {
        WorkbenchClass cls = requireClass(teacherId, classRef);
        int weekday = requireDay(day);

        WorkbenchStateService.StateMutation<Map<String, Object>> mutation = stateService.mutateState(
                teacherId, expectedVersion, root -> {
                    Period period = resolvePeriod(root, periodRef);
                    ObjectNode tt = object(root, "tt");
                    String key = weekday + "|" + period.id;
                    JsonNode slot = tt.get(key);
                    boolean removed = false;
                    if (slot instanceof ObjectNode) {
                        String cid = slot.path("cid").asText("");
                        if (cls.getStateId().equals(cid)) {
                            tt.remove(key);
                            removed = true;
                        } else if (!cid.isBlank()) {
                            throw new BusinessException(409,
                                    "这个时间排的是别的班，不是《" + cls.getName() + "》，没有删除");
                        } else {
                            throw new BusinessException(409,
                                    "这个时间排的是「" + slot.path("kind").asText("其他")
                                            + "」，不是《" + cls.getName() + "》的课，没有删除");
                        }
                    }

                    Map<String, Object> info = new LinkedHashMap<>();
                    info.put("classId", cls.getStateId());
                    info.put("className", cls.getName());
                    info.put("day", weekday);
                    info.put("periodId", period.id);
                    info.put("period", period.name);
                    info.put("removed", removed);
                    return info;
                });
        Map<String, Object> info = mutation.getValue();
        info.put("version", mutation.getVersion());
        return info;
    }

    /**
     * 设置值日：整组替换 {@code duty[classId]["<day>"]}。
     * 学生可以传 id / 学号 / 姓名，必须都在这个班里；重复的自动去重。
     */
    @Transactional
    public Map<String, Object> setDuty(Long teacherId, String classRef, Integer day,
                                       List<String> students, Integer expectedVersion) {
        WorkbenchClass cls = requireClass(teacherId, classRef);
        int weekday = requireDay(day);
        List<String> refs = students == null ? List.of() : students;

        WorkbenchStateService.StateMutation<Map<String, Object>> mutation = stateService.mutateState(
                teacherId, expectedVersion, root -> {
                    ArrayNode classes = classesArray(root);
                    ObjectNode classNode = findClassNode(classes, cls.getStateId());
                    if (classNode == null) {
                        throw new BusinessException(409, "工作台里的班级已被其他窗口修改，请刷新后再试");
                    }
                    ArrayNode classStudents = ensureArray(classNode, "students");
                    ArrayNode list = objectMapper.createArrayNode();
                    List<String> names = new ArrayList<>();
                    Set<String> seen = new LinkedHashSet<>();
                    for (String ref : refs) {
                        JsonNode student = findStudentNode(classStudents, ref);
                        String sid = text(student, "id");
                        if (sid.isEmpty() || !seen.add(sid)) {
                            continue;
                        }
                        list.add(sid);
                        names.add(text(student, "name"));
                    }

                    ObjectNode duty = object(root, "duty");
                    JsonNode current = duty.get(cls.getStateId());
                    ObjectNode classDuty = current instanceof ObjectNode
                            ? (ObjectNode) current
                            : objectMapper.createObjectNode();
                    classDuty.set(String.valueOf(weekday), list);
                    duty.set(cls.getStateId(), classDuty);

                    Map<String, Object> info = new LinkedHashMap<>();
                    info.put("classId", cls.getStateId());
                    info.put("className", cls.getName());
                    info.put("day", weekday);
                    info.put("students", names);
                    return info;
                });
        Map<String, Object> info = mutation.getValue();
        info.put("version", mutation.getVersion());
        return info;
    }

    /** 清空某一天的值日；这一天本来没有安排也算成功（幂等）。 */
    @Transactional
    public Map<String, Object> clearDuty(Long teacherId, String classRef, Integer day,
                                         Integer expectedVersion) {
        WorkbenchClass cls = requireClass(teacherId, classRef);
        int weekday = requireDay(day);

        WorkbenchStateService.StateMutation<Map<String, Object>> mutation = stateService.mutateState(
                teacherId, expectedVersion, root -> {
                    ObjectNode duty = object(root, "duty");
                    JsonNode current = duty.get(cls.getStateId());
                    boolean cleared = false;
                    if (current instanceof ObjectNode) {
                        ObjectNode classDuty = (ObjectNode) current;
                        if (classDuty.has(String.valueOf(weekday))) {
                            classDuty.remove(String.valueOf(weekday));
                            cleared = true;
                        }
                    }

                    Map<String, Object> info = new LinkedHashMap<>();
                    info.put("classId", cls.getStateId());
                    info.put("className", cls.getName());
                    info.put("day", weekday);
                    info.put("cleared", cleared);
                    return info;
                });
        Map<String, Object> info = mutation.getValue();
        info.put("version", mutation.getVersion());
        return info;
    }

    // ------------------------------------------------------------------
    // 写：座位 / 成绩（state_json 片段，走同一套 mutateState）
    // ------------------------------------------------------------------

    /**
     * 安排座位：{@code classes[].seats[studentId] = 座位键}。
     *
     * <p>座位键沿用前端格式：普通课桌 {@code 行-列}（从 0 开始），讲台两侧 {@code L0 / R0}。
     * 同一个座位已经有人时返回 409，不会静默覆盖。</p>
     */
    @Transactional
    public Map<String, Object> setSeat(Long teacherId, String classRef, String studentRef,
                                       String seatRef, Integer expectedVersion) {
        WorkbenchClass cls = requireClass(teacherId, classRef);
        String seat = normalizeSeat(seatRef);

        WorkbenchStateService.StateMutation<Map<String, Object>> mutation = stateService.mutateState(
                teacherId, expectedVersion, root -> {
                    ObjectNode classNode = findClassNode(classesArray(root), cls.getStateId());
                    if (classNode == null) {
                        throw new BusinessException(409, "工作台里的班级已被其他窗口修改，请刷新后再试");
                    }
                    JsonNode student = findStudentNode(ensureArray(classNode, "students"), studentRef);
                    String sid = text(student, "id");
                    ObjectNode seats = object(classNode, "seats");
                    Iterator<Map.Entry<String, JsonNode>> iterator = seats.fields();
                    while (iterator.hasNext()) {
                        Map.Entry<String, JsonNode> entry = iterator.next();
                        if (!entry.getKey().equals(sid) && seat.equals(entry.getValue().asText(""))) {
                            throw new BusinessException(409, "这个座位已经有人了，先给那位同学换座位");
                        }
                    }
                    seats.put(sid, seat);

                    Map<String, Object> info = new LinkedHashMap<>();
                    info.put("classId", cls.getStateId());
                    info.put("className", cls.getName());
                    info.put("student", text(student, "name"));
                    info.put("seat", seat);
                    return info;
                });
        Map<String, Object> info = mutation.getValue();
        info.put("version", mutation.getVersion());
        return info;
    }

    /** 清空某位学生的座位；本来没排也返回成功（幂等）。 */
    @Transactional
    public Map<String, Object> clearSeat(Long teacherId, String classRef, String studentRef,
                                         Integer expectedVersion) {
        WorkbenchClass cls = requireClass(teacherId, classRef);

        WorkbenchStateService.StateMutation<Map<String, Object>> mutation = stateService.mutateState(
                teacherId, expectedVersion, root -> {
                    ObjectNode classNode = findClassNode(classesArray(root), cls.getStateId());
                    if (classNode == null) {
                        throw new BusinessException(409, "工作台里的班级已被其他窗口修改，请刷新后再试");
                    }
                    JsonNode student = findStudentNode(ensureArray(classNode, "students"), studentRef);
                    String sid = text(student, "id");
                    ObjectNode seats = object(classNode, "seats");
                    boolean cleared = seats.has(sid);
                    seats.remove(sid);

                    Map<String, Object> info = new LinkedHashMap<>();
                    info.put("classId", cls.getStateId());
                    info.put("className", cls.getName());
                    info.put("student", text(student, "name"));
                    info.put("cleared", cleared);
                    return info;
                });
        Map<String, Object> info = mutation.getValue();
        info.put("version", mutation.getVersion());
        return info;
    }

    /**
     * 自动排座：按班级名单顺序，行优先填进 {@code rows × cols} 的座位网格。
     *
     * <p>座位键仍是 {@code 行-列}（从 0 开始），起始格由 {@code startRow / startCol} 决定。
     * {@code keepExisting=false}（默认）先清空本班座位再整批重排；{@code true} 时保留已有座位，
     * 只给没座位的学生补空位。座位不够时整批失败（400），不会排一半。</p>
     */
    @Transactional
    public Map<String, Object> autoSeat(Long teacherId, String classRef, int rows, int cols,
                                        int startRow, int startCol, boolean keepExisting,
                                        Integer expectedVersion) {
        WorkbenchClass cls = requireClass(teacherId, classRef);
        if (rows <= 0 || cols <= 0) {
            throw new BusinessException(400, "排数和列数都要大于 0");
        }
        if (startRow < 0 || startCol < 0) {
            throw new BusinessException(400, "起始排、起始列不能小于 0");
        }
        // 与 normalizeSeat 的上限保持一致：行 0-11、列 0-29。
        if (startRow + rows - 1 > 11 || startCol + cols - 1 > 29) {
            throw new BusinessException(400, "座位网格超出范围：行最多到 11，列最多到 29");
        }

        WorkbenchStateService.StateMutation<Map<String, Object>> mutation = stateService.mutateState(
                teacherId, expectedVersion, root -> {
                    ObjectNode classNode = findClassNode(classesArray(root), cls.getStateId());
                    if (classNode == null) {
                        throw new BusinessException(409, "工作台里的班级已被其他窗口修改，请刷新后再试");
                    }
                    ArrayNode students = ensureArray(classNode, "students");
                    ObjectNode seats = object(classNode, "seats");
                    if (!keepExisting) {
                        seats.removeAll();
                    }

                    List<JsonNode> roster = new ArrayList<>();
                    for (JsonNode student : students) {
                        if (!student.isObject()) {
                            continue;
                        }
                        if (text(student, "id").isEmpty()) {
                            throw new BusinessException(400, "班级名单里有学生缺少 id，无法排座");
                        }
                        roster.add(student);
                    }

                    Set<String> occupied = new LinkedHashSet<>();
                    for (JsonNode value : seats) {
                        if (value != null && !value.isNull()) {
                            occupied.add(value.asText(""));
                        }
                    }

                    List<JsonNode> pending = new ArrayList<>();
                    for (JsonNode student : roster) {
                        // keepExisting 时，已经有座位的学生保持不动。
                        if (keepExisting && seats.has(text(student, "id"))) {
                            continue;
                        }
                        pending.add(student);
                    }

                    int slots = rows * cols;
                    int freeSlots = slots;
                    if (keepExisting) {
                        for (String seat : occupied) {
                            if (inGrid(seat, rows, cols, startRow, startCol)) {
                                freeSlots--;
                            }
                        }
                    }
                    if (pending.size() > freeSlots) {
                        throw new BusinessException(400,
                                "座位不够：这个班有 " + roster.size() + " 人，待排 " + pending.size()
                                        + " 人，但 " + rows + " 排 × " + cols + " 列只剩 " + freeSlots
                                        + " 个空位（保留已有座位：" + keepExisting + "）");
                    }

                    List<Map<String, Object>> assigned = new ArrayList<>();
                    int index = 0;
                    for (JsonNode student : pending) {
                        String seat = null;
                        while (index < slots) {
                            int row = startRow + index / cols;
                            int col = startCol + index % cols;
                            index++;
                            String candidate = row + "-" + col;
                            if (!occupied.contains(candidate)) {
                                seat = candidate;
                                break;
                            }
                        }
                        if (seat == null) {
                            // 上面的容量校验已挡住，这里只是防御。
                            throw new BusinessException(400, "座位不够，未做任何改动");
                        }
                        String sid = text(student, "id");
                        seats.put(sid, seat);
                        occupied.add(seat);
                        Map<String, Object> item = new LinkedHashMap<>();
                        item.put("studentId", sid);
                        item.put("student", text(student, "name"));
                        item.put("seat", seat);
                        assigned.add(item);
                    }

                    Map<String, Object> info = new LinkedHashMap<>();
                    info.put("classId", cls.getStateId());
                    info.put("className", cls.getName());
                    info.put("rows", rows);
                    info.put("cols", cols);
                    info.put("keepExisting", keepExisting);
                    info.put("count", assigned.size());
                    info.put("assigned", assigned);
                    return info;
                });
        Map<String, Object> info = mutation.getValue();
        info.put("version", mutation.getVersion());
        return info;
    }

    private boolean inGrid(String seat, int rows, int cols, int startRow, int startCol) {
        if (seat == null) {
            return false;
        }
        Matcher matcher = Pattern.compile("^(\\d{1,2})-(\\d{1,2})$").matcher(seat.trim());
        if (!matcher.matches()) {
            return false;
        }
        int row = Integer.parseInt(matcher.group(1));
        int col = Integer.parseInt(matcher.group(2));
        return row >= startRow && row < startRow + rows
                && col >= startCol && col < startCol + cols;
    }

    /**
     * 登记成绩：{@code exams[].scores[studentId][partName] = 分数}。
     *
     * <p>考试必须是这个班关联的考试；分数不能超过该分项满分。单分项考试可以不给 {@code part}。</p>
     */
    @Transactional
    public Map<String, Object> setScore(Long teacherId, String classRef, String examRef,
                                        String studentRef, String partRef, Double score,
                                        Integer expectedVersion) {
        WorkbenchClass cls = requireClass(teacherId, classRef);
        if (score == null || score < 0) {
            throw new BusinessException(400, "分数不能小于 0");
        }

        WorkbenchStateService.StateMutation<Map<String, Object>> mutation = stateService.mutateState(
                teacherId, expectedVersion, root -> {
                    ObjectNode classNode = findClassNode(classesArray(root), cls.getStateId());
                    if (classNode == null) {
                        throw new BusinessException(409, "工作台里的班级已被其他窗口修改，请刷新后再试");
                    }
                    JsonNode student = findStudentNode(ensureArray(classNode, "students"), studentRef);
                    String sid = text(student, "id");
                    ObjectNode exam = requireExamNode(root, examRef, cls.getStateId());
                    JsonNode part = requireExamPart(exam, partRef);
                    String partName = text(part, "name");
                    double full = part.path("full").asDouble(100);
                    if (score > full) {
                        throw new BusinessException(400,
                                "分数不能超过满分 " + numberText(full) + "（" + partName + "）");
                    }

                    ObjectNode scores = object(exam, "scores");
                    JsonNode rowNode = scores.get(sid);
                    ObjectNode row = rowNode instanceof ObjectNode
                            ? (ObjectNode) rowNode
                            : objectMapper.createObjectNode();
                    row.put(partName, score);
                    scores.set(sid, row);

                    Map<String, Object> info = new LinkedHashMap<>();
                    info.put("classId", cls.getStateId());
                    info.put("className", cls.getName());
                    info.put("examId", text(exam, "id"));
                    info.put("examName", text(exam, "name"));
                    info.put("student", text(student, "name"));
                    info.put("part", partName);
                    info.put("score", score);
                    info.put("full", full);
                    return info;
                });
        Map<String, Object> info = mutation.getValue();
        info.put("version", mutation.getVersion());
        return info;
    }

    /** 清空某位学生某场考试（某个分项）的成绩；本来没登记也返回成功（幂等）。 */
    @Transactional
    public Map<String, Object> clearScore(Long teacherId, String classRef, String examRef,
                                          String studentRef, String partRef, Integer expectedVersion) {
        WorkbenchClass cls = requireClass(teacherId, classRef);

        WorkbenchStateService.StateMutation<Map<String, Object>> mutation = stateService.mutateState(
                teacherId, expectedVersion, root -> {
                    ObjectNode classNode = findClassNode(classesArray(root), cls.getStateId());
                    if (classNode == null) {
                        throw new BusinessException(409, "工作台里的班级已被其他窗口修改，请刷新后再试");
                    }
                    JsonNode student = findStudentNode(ensureArray(classNode, "students"), studentRef);
                    String sid = text(student, "id");
                    ObjectNode exam = requireExamNode(root, examRef, cls.getStateId());
                    JsonNode part = requireExamPart(exam, partRef);
                    String partName = text(part, "name");

                    ObjectNode scores = object(exam, "scores");
                    JsonNode rowNode = scores.get(sid);
                    boolean cleared = false;
                    if (rowNode instanceof ObjectNode) {
                        ObjectNode row = (ObjectNode) rowNode;
                        if (row.has(partName)) {
                            row.remove(partName);
                            cleared = true;
                        }
                        if (row.size() == 0) {
                            scores.remove(sid);
                        }
                    }

                    Map<String, Object> info = new LinkedHashMap<>();
                    info.put("classId", cls.getStateId());
                    info.put("className", cls.getName());
                    info.put("examId", text(exam, "id"));
                    info.put("examName", text(exam, "name"));
                    info.put("student", text(student, "name"));
                    info.put("part", partName);
                    info.put("cleared", cleared);
                    return info;
                });
        Map<String, Object> info = mutation.getValue();
        info.put("version", mutation.getVersion());
        return info;
    }

    // ------------------------------------------------------------------
    // 权限：任何按 id 的操作都必须校验 teacherId
    // ------------------------------------------------------------------

    private WorkbenchClass requireClass(Long teacherId, String ref) {
        if (ref == null || ref.isBlank()) {
            throw new BusinessException(400, "缺少班级 id");
        }
        String key = ref.trim();
        if (isNumeric(key)) {
            WorkbenchClass entity = classRepository.findById(Long.parseLong(key))
                    .orElseThrow(() -> new BusinessException(404, "工作台里没有这个班级"));
            requireOwner(teacherId, entity.getTeacherId());
            return entity;
        }
        Optional<WorkbenchClass> own = classRepository.findByTeacherIdAndStateId(teacherId, key);
        if (own.isPresent()) {
            return own.get();
        }
        if (!classRepository.findByStateId(key).isEmpty()) {
            throw new BusinessException(403, "无权操作其它教师的班级");
        }
        throw new BusinessException(404, "工作台里没有这个班级");
    }

    private WorkbenchStudent requireStudent(WorkbenchClass owner, String ref) {
        if (ref == null || ref.isBlank()) {
            throw new BusinessException(400, "缺少学生 id");
        }
        String key = ref.trim();
        if (isNumeric(key)) {
            WorkbenchStudent entity = studentRepository.findById(Long.parseLong(key))
                    .orElseThrow(() -> new BusinessException(404, "工作台里没有这名学生"));
            requireOwner(owner.getTeacherId(), entity.getTeacherId());
            if (!owner.getId().equals(entity.getClassId())) {
                throw new BusinessException(404, "这名学生不在该班级里");
            }
            return entity;
        }
        Optional<WorkbenchStudent> own = studentRepository.findByClassIdAndStateId(owner.getId(), key);
        if (own.isPresent()) {
            return own.get();
        }
        if (!studentRepository.findByStateId(key).isEmpty()) {
            throw new BusinessException(403, "无权操作其它教师的学生");
        }
        throw new BusinessException(404, "工作台里没有这名学生");
    }

    private void requireOwner(Long teacherId, Long ownerTeacherId) {
        if (teacherId == null || !teacherId.equals(ownerTeacherId)) {
            throw new BusinessException(403, "无权操作其它教师的工作台数据");
        }
    }

    // ------------------------------------------------------------------
    // JSON 片段工具
    // ------------------------------------------------------------------

    private ArrayNode classesArray(ObjectNode root) {
        return ensureArray(root, "classes");
    }

    private ObjectNode settings(ObjectNode root) {
        JsonNode current = root.get("settings");
        if (current instanceof ObjectNode) {
            return (ObjectNode) current;
        }
        ObjectNode settings = objectMapper.createObjectNode();
        root.set("settings", settings);
        return settings;
    }

    private ArrayNode ensureArray(ObjectNode parent, String field) {
        JsonNode current = parent.get(field);
        if (current instanceof ArrayNode) {
            return (ArrayNode) current;
        }
        ArrayNode created = objectMapper.createArrayNode();
        parent.set(field, created);
        return created;
    }

    private ObjectNode findClassNode(ArrayNode classes, String stateId) {
        if (stateId == null || stateId.isEmpty()) {
            return null;
        }
        for (JsonNode node : classes) {
            if (node.isObject() && stateId.equals(text(node, "id"))) {
                return (ObjectNode) node;
            }
        }
        return null;
    }

    private ObjectNode object(ObjectNode parent, String field) {
        JsonNode current = parent.get(field);
        if (current instanceof ObjectNode) {
            return (ObjectNode) current;
        }
        ObjectNode created = objectMapper.createObjectNode();
        parent.set(field, created);
        return created;
    }

    private int requireDay(Integer day) {
        if (day == null || day < 1 || day > 7) {
            throw new BusinessException(400, "星期几取 1-7（周一到周日）");
        }
        return day;
    }

    private String normalizeClassKind(String kind) {
        String value = truncate(kind, MAX_KIND);
        if (value.isEmpty()) {
            return "正课";
        }
        if (!CLASS_KINDS.contains(value)) {
            throw new BusinessException(400,
                    "课程类型只能是：" + String.join(" / ", CLASS_KINDS));
        }
        return value;
    }

    /** 节次解析：支持 id（p1）、第几节（1 / 第1节 / 第一节）、节次名（早读）。 */
    private Period resolvePeriod(ObjectNode root, String ref) {
        String key = ref == null ? "" : ref.trim();
        if (key.isEmpty()) {
            throw new BusinessException(400, "缺少节次");
        }
        JsonNode periods = settings(root).path("periods");
        if (!periods.isArray() || periods.size() == 0) {
            throw new BusinessException(400, "工作台还没有节次设置，请先到工作台设置作息");
        }
        for (JsonNode node : periods) {
            if (key.equals(text(node, "id"))) {
                return period(node);
            }
        }
        for (JsonNode node : periods) {
            if (key.equals(text(node, "name"))) {
                return period(node);
            }
        }
        Integer number = periodNumber(key);
        if (number != null) {
            String name = "第" + number + "节";
            for (JsonNode node : periods) {
                if (name.equals(text(node, "name"))) {
                    return period(node);
                }
            }
            if (number >= 1 && number <= periods.size()) {
                return period(periods.get(number - 1));
            }
            throw new BusinessException(400, "节次超出范围：工作台一共 " + periods.size() + " 节");
        }
        List<String> names = new ArrayList<>();
        for (JsonNode node : periods) {
            names.add(text(node, "name"));
        }
        throw new BusinessException(400,
                "没有找到节次「" + key + "」，可用：" + String.join(" / ", names));
    }

    private Period period(JsonNode node) {
        return new Period(text(node, "id"), text(node, "name"));
    }

    private Integer periodNumber(String raw) {
        Matcher matcher = Pattern.compile("^第?([0-9]+|[一二三四五六七八九十]+)节?$")
                .matcher(raw.trim().replace(" ", ""));
        if (!matcher.matches()) {
            return null;
        }
        String number = matcher.group(1);
        if (number.chars().allMatch(Character::isDigit)) {
            try {
                return Integer.parseInt(number);
            } catch (NumberFormatException e) {
                return null;
            }
        }
        return chineseNumber(number);
    }

    private Integer chineseNumber(String value) {
        String digits = "一二三四五六七八九";
        if ("十".equals(value)) {
            return 10;
        }
        if (value.length() == 1) {
            int index = digits.indexOf(value.charAt(0));
            return index >= 0 ? index + 1 : null;
        }
        if (value.length() == 2 && value.charAt(0) == '十') {
            int index = digits.indexOf(value.charAt(1));
            return index >= 0 ? 10 + index + 1 : null;
        }
        if (value.length() == 2 && value.charAt(1) == '十') {
            int index = digits.indexOf(value.charAt(0));
            return index >= 0 ? (index + 1) * 10 : null;
        }
        return null;
    }

    /** 在班级的 students[] 里按 id / 学号 / 姓名找人；姓名重名要求改用学号或 id。 */
    private JsonNode findStudentNode(ArrayNode students, String ref) {
        if (ref == null || ref.isBlank()) {
            throw new BusinessException(400, "值日学生不能为空");
        }
        String key = ref.trim();
        for (JsonNode student : students) {
            if (student.isObject() && key.equals(text(student, "id"))) {
                return student;
            }
        }
        List<JsonNode> byNo = new ArrayList<>();
        List<JsonNode> byName = new ArrayList<>();
        for (JsonNode student : students) {
            if (!student.isObject()) {
                continue;
            }
            // state_json 里学号字段叫 no；镜像 VO 叫 studentNo，两个都认。
            if (key.equals(text(student, "no")) || key.equals(text(student, "studentNo"))) {
                byNo.add(student);
            }
            if (key.equals(text(student, "name"))) {
                byName.add(student);
            }
        }
        if (byNo.size() == 1) {
            return byNo.get(0);
        }
        if (byNo.size() > 1) {
            throw new BusinessException(400, "这个班里有 " + byNo.size() + " 个学号都是「" + key + "」的学生");
        }
        if (byName.size() == 1) {
            return byName.get(0);
        }
        if (byName.size() > 1) {
            throw new BusinessException(400,
                    "这个班里有 " + byName.size() + " 个叫「" + key + "」的学生，请用学号或学生 id 指定");
        }
        throw new BusinessException(404, "这个班里没有找到学生「" + key + "」");
    }

    /** 座位键：普通课桌 行-列（0 起），讲台两侧 L0 / R0（兼容历史演示数据的 M0）。 */
    private String normalizeSeat(String ref) {
        String key = ref == null ? "" : ref.trim().replace(" ", "");
        if (key.isEmpty()) {
            throw new BusinessException(400, "缺少座位");
        }
        Matcher grid = Pattern.compile("^(\\d{1,2})-(\\d{1,2})$").matcher(key);
        if (grid.matches()) {
            int row = Integer.parseInt(grid.group(1));
            int col = Integer.parseInt(grid.group(2));
            if (row <= 11 && col <= 29) {
                return row + "-" + col;
            }
        }
        Matcher side = Pattern.compile("^([A-Za-z])(\\d{1,2})$").matcher(key);
        if (side.matches()) {
            int index = Integer.parseInt(side.group(2));
            if (index <= 2) {
                return side.group(1).toUpperCase() + index;
            }
        }
        throw new BusinessException(400, "座位键要写成 行-列（从 0 开始，如 2-1）或 L0 / R0");
    }

    /** 在这个班关联的考试里按 id / 标题找考试；同名考试要求改用 id。 */
    private ObjectNode requireExamNode(ObjectNode root, String ref, String classStateId) {
        String key = ref == null ? "" : ref.trim();
        if (key.isEmpty()) {
            throw new BusinessException(400, "缺少考试");
        }
        ArrayNode exams = ensureArray(root, "exams");
        JsonNode byId = null;
        List<JsonNode> byName = new ArrayList<>();
        for (JsonNode exam : exams) {
            if (!exam.isObject() || !arrayContainsText(exam.path("cids"), classStateId)) {
                continue;
            }
            if (key.equals(text(exam, "id"))) {
                byId = exam;
            }
            if (key.equals(text(exam, "name"))) {
                byName.add(exam);
            }
        }
        if (byId != null) {
            return (ObjectNode) byId;
        }
        if (byName.size() == 1) {
            return (ObjectNode) byName.get(0);
        }
        if (byName.size() > 1) {
            throw new BusinessException(409,
                    "这个班有 " + byName.size() + " 场考试都叫《" + key + "》，请改用考试 id 指定");
        }
        throw new BusinessException(404, "这个班的考试里没有找到《" + key + "》");
    }

    /** 分项解析：单分项考试可不填；多分项必须给名称。 */
    private JsonNode requireExamPart(JsonNode exam, String ref) {
        JsonNode parts = exam.path("parts");
        if (!parts.isArray() || parts.size() == 0) {
            throw new BusinessException(400, "这场考试还没有分项，请先在工作台补上分项和满分");
        }
        String key = ref == null ? "" : ref.trim();
        if (key.isEmpty()) {
            if (parts.size() == 1) {
                return parts.get(0);
            }
            List<String> names = new ArrayList<>();
            for (JsonNode part : parts) {
                names.add(text(part, "name"));
            }
            throw new BusinessException(400,
                    "这场考试有多个分项，请指定： " + String.join(" / ", names));
        }
        for (JsonNode part : parts) {
            if (key.equals(text(part, "name"))) {
                return part;
            }
        }
        List<String> names = new ArrayList<>();
        for (JsonNode part : parts) {
            names.add(text(part, "name"));
        }
        throw new BusinessException(400,
                "这场考试没有分项「" + key + "」，可用： " + String.join(" / ", names));
    }

    private boolean arrayContainsText(JsonNode array, String value) {
        if (!array.isArray()) {
            return false;
        }
        for (JsonNode node : array) {
            if (value.equals(node.asText(""))) {
                return true;
            }
        }
        return false;
    }

    private String numberText(double value) {
        if (value == Math.rint(value)) {
            return String.valueOf((long) value);
        }
        return String.valueOf(Math.round(value * 100.0) / 100.0);
    }

    /** 解析后的节次：id 用于 tt 的 key，name 用于回复。 */
    private static final class Period {
        private final String id;
        private final String name;

        private Period(String id, String name) {
            this.id = id;
            this.name = name;
        }
    }

    private void ensureUniqueName(ArrayNode classes, String name, String exceptStateId) {
        for (JsonNode node : classes) {
            if (!node.isObject()) {
                continue;
            }
            String stateId = text(node, "id");
            if (exceptStateId != null && exceptStateId.equals(stateId)) {
                continue;
            }
            if (name.equals(text(node, "name"))) {
                throw new BusinessException(400, "已经有一个「" + name + "」了");
            }
        }
    }

    private void ensureStudentUnique(ArrayNode students, String name, String studentNo) {
        boolean sameName = false;
        for (JsonNode node : students) {
            if (!node.isObject()) {
                continue;
            }
            String existingNo = text(node, "no");
            if (!studentNo.isEmpty() && studentNo.equals(existingNo)) {
                throw new BusinessException(400, "学号 " + studentNo + " 已经是 "
                        + text(node, "name") + " 的了，换一个学号");
            }
            if (name.equals(text(node, "name"))) {
                sameName = true;
            }
        }
        if (sameName && studentNo.isEmpty()) {
            throw new BusinessException(400, "班里已经有同名学生，请提供学号把两个人区分开");
        }
    }

    private void removeFromArray(ArrayNode array, JsonNode target) {
        for (int i = 0; i < array.size(); i++) {
            if (array.get(i) == target) {
                array.remove(i);
                return;
            }
        }
    }

    private String text(JsonNode node, String field) {
        if (node == null) {
            return "";
        }
        JsonNode value = node.get(field);
        if (value == null || value.isNull()) {
            return "";
        }
        return value.asText("").trim();
    }

    private String requireName(String raw) {
        String name = truncate(raw, MAX_NAME);
        if (name.isEmpty()) {
            throw new BusinessException(400, "班级名称不能为空");
        }
        return name;
    }

    private String truncate(String value, int max) {
        if (value == null) {
            return "";
        }
        String trimmed = value.trim();
        return trimmed.length() <= max ? trimmed : trimmed.substring(0, max);
    }

    private String normalizeGender(String raw) {
        if (raw == null || raw.isBlank()) {
            return "";
        }
        String value = raw.trim().toLowerCase();
        if (value.equals("f") || value.equals("女") || value.equals("female") || value.equals("girl")) {
            return "F";
        }
        if (value.equals("m") || value.equals("男") || value.equals("male") || value.equals("boy")) {
            return "M";
        }
        return truncate(raw, 4);
    }

    private String newStateId(String prefix) {
        return prefix + Long.toString(System.currentTimeMillis(), 36)
                + Integer.toString(ThreadLocalRandom.current().nextInt(36 * 36 * 36), 36);
    }

    private boolean isNumeric(String value) {
        return value.chars().allMatch(Character::isDigit);
    }

    // ------------------------------------------------------------------
    // VO
    // ------------------------------------------------------------------

    private WorkbenchClassVO toVO(WorkbenchClass entity, int studentCount) {
        WorkbenchClassVO vo = new WorkbenchClassVO();
        vo.setId(entity.getId());
        vo.setStateId(entity.getStateId());
        vo.setName(entity.getName());
        vo.setRoom(entity.getRoom());
        vo.setHeadTeacher(Boolean.TRUE.equals(entity.getIsHeadTeacher()));
        vo.setSortOrder(entity.getSortOrder());
        vo.setStudentCount(studentCount);
        return vo;
    }

    private List<WorkbenchStudentVO> toStudentVOs(List<WorkbenchStudent> students) {
        List<WorkbenchStudentVO> result = new ArrayList<>(students.size());
        for (WorkbenchStudent student : students) {
            result.add(toVO(student));
        }
        return result;
    }

    private WorkbenchStudentVO toVO(WorkbenchStudent entity) {
        WorkbenchStudentVO vo = new WorkbenchStudentVO();
        vo.setId(entity.getId());
        vo.setClassId(entity.getClassId());
        vo.setStateId(entity.getStateId());
        vo.setName(entity.getName());
        vo.setStudentNo(entity.getStudentNo());
        vo.setGender(entity.getGender());
        vo.setSortOrder(entity.getSortOrder());
        return vo;
    }
}
