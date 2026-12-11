package com.vtr.controller;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.vtr.common.Result;
import com.vtr.common.exception.BusinessException;
import com.vtr.dto.WorkbenchClassCreateDTO;
import com.vtr.dto.WorkbenchClassUpdateDTO;
import com.vtr.dto.WorkbenchDutySetDTO;
import com.vtr.dto.WorkbenchScoreSetDTO;
import com.vtr.dto.WorkbenchSeatAutoDTO;
import com.vtr.dto.WorkbenchSeatSetDTO;
import com.vtr.dto.WorkbenchStudentAddDTO;
import com.vtr.dto.WorkbenchTimetableBatchSetDTO;
import com.vtr.dto.WorkbenchTimetableSetDTO;
import com.vtr.security.SecurityUtils;
import com.vtr.service.WorkbenchClassService;
import com.vtr.service.WorkbenchOverviewService;
import com.vtr.vo.WorkbenchClassVO;
import com.vtr.vo.WorkbenchStudentVO;
import lombok.RequiredArgsConstructor;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.*;

import javax.validation.Valid;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

/**
 * 教师工作台「班级 / 学生」结构化接口。
 *
 * <p>只做工作台（{@code /api/workbench}）里的班级和学生，不碰 VTR 教学班（{@code /api/classes}）。
 * 所有按 id 的操作都会校验 {@code teacherId = 当前登录教师}，越权返回 403。</p>
 */
@RestController
@RequestMapping("/api/workbench/classes")
@RequiredArgsConstructor
public class WorkbenchClassController {

    private final WorkbenchClassService workbenchClassService;
    private final WorkbenchOverviewService workbenchOverviewService;
    private final ObjectMapper objectMapper;

    /** 我的工作台班级列表（带学生数）。 */
    @GetMapping
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<List<WorkbenchClassVO>> listClasses() {
        return Result.success(workbenchClassService.listClasses(currentTeacherId()));
    }

    /**
     * 班级全景（只读）：课表 / 值日 / 座位 / 成绩 / 作业 / 档案。
     *
     * <p>数据直接从 {@code state_json} 按需解析，不落库、不改数据。</p>
     */
    @GetMapping("/{id}/overview")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<Map<String, Object>> classOverview(@PathVariable String id) {
        return Result.success(workbenchOverviewService.overview(currentTeacherId(), id));
    }

    /** 建班：{name, room?, headTeacher?}。 */
    @PostMapping
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<WorkbenchClassVO> createClass(@Valid @RequestBody WorkbenchClassCreateDTO dto,
                                                @RequestParam(required = false) Integer version) {
        WorkbenchClassVO vo = workbenchClassService.createClass(
                currentTeacherId(), dto.getName(), dto.getRoom(), dto.getHeadTeacher(), version);
        return Result.success("已创建班级", vo);
    }

    /** 改名 / 改教室 / 设班主任班。 */
    @PutMapping("/{id}")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<WorkbenchClassVO> updateClass(@PathVariable String id,
                                                @Valid @RequestBody WorkbenchClassUpdateDTO dto,
                                                @RequestParam(required = false) Integer version) {
        WorkbenchClassVO vo = workbenchClassService.updateClass(
                currentTeacherId(), id, dto.getName(), dto.getRoom(), dto.getHeadTeacher(), version);
        return Result.success("已保存", vo);
    }

    /** 某个班的学生名单。 */
    @GetMapping("/{id}/students")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<List<WorkbenchStudentVO>> listStudents(@PathVariable String id) {
        return Result.success(workbenchClassService.listStudents(currentTeacherId(), id));
    }

    /**
     * 加学生：单条 {@code {name, studentNo?, gender?}}，或数组，
     * 或 {@code {students: [...]}}，都支持。
     */
    @PostMapping("/{id}/students")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<List<WorkbenchStudentVO>> addStudents(@PathVariable String id,
                                                        @RequestBody JsonNode body,
                                                        @RequestParam(required = false) Integer version) {
        List<WorkbenchStudentAddDTO> inputs = parseStudents(body);
        List<WorkbenchStudentVO> students = workbenchClassService.addStudents(
                currentTeacherId(), id, inputs, version);
        String names = students.stream().map(WorkbenchStudentVO::getName)
                .collect(java.util.stream.Collectors.joining("、"));
        return Result.success("已添加 " + students.size() + " 名学生： " + names, students);
    }

    /** 移除学生。R3：调用方必须先完成两次确认。 */
    @DeleteMapping("/{id}/students/{studentId}")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<WorkbenchStudentVO> removeStudent(@PathVariable String id,
                                                    @PathVariable String studentId,
                                                    @RequestParam(required = false) Integer version) {
        WorkbenchStudentVO removed = workbenchClassService.removeStudent(
                currentTeacherId(), id, studentId, version);
        return Result.success("已移除学生", removed);
    }

    /**
     * 排课：把某个班排进周课表的某一格。
     *
     * <p>body {@code {day, period, kind?, room?, note?}}；{@code period} 支持节次 id /
     * 第几节 / 节次名。写入的是工作台的 {@code tt}，不是 VTR 课程表。</p>
     */
    @PutMapping("/{id}/timetable")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<Map<String, Object>> setTimetable(@PathVariable String id,
                                                    @Valid @RequestBody WorkbenchTimetableSetDTO dto,
                                                    @RequestParam(required = false) Integer version) {
        return Result.success("已排课", workbenchClassService.setTimetable(
                currentTeacherId(), id, dto.getDay(), dto.getPeriod(),
                dto.getKind(), dto.getRoom(), dto.getNote(), version));
    }

    /** 整表调课：批量写入一个班一周的课表。body {@code {cells:[{day, period, kind?, room?, note?}]}}。 */
    @PutMapping("/{id}/timetable/batch")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<Map<String, Object>> setTimetableBatch(@PathVariable String id,
                                                         @Valid @RequestBody WorkbenchTimetableBatchSetDTO dto,
                                                         @RequestParam(required = false) Integer version) {
        return Result.success("已整表调课", workbenchClassService.setTimetableBatch(
                currentTeacherId(), id, dto.getCells(), version));
    }

    /** 取消排课：只删这个班在某一格的课。 */
    @DeleteMapping("/{id}/timetable")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<Map<String, Object>> removeTimetable(@PathVariable String id,
                                                       @RequestParam Integer day,
                                                       @RequestParam String period,
                                                       @RequestParam(required = false) Integer version) {
        return Result.success("已取消排课", workbenchClassService.removeTimetable(
                currentTeacherId(), id, day, period, version));
    }

    /** 设置值日：body {@code {day, students:[姓名 / 学号 / 学生 id]}}，整组替换。 */
    @PutMapping("/{id}/duty")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<Map<String, Object>> setDuty(@PathVariable String id,
                                               @Valid @RequestBody WorkbenchDutySetDTO dto,
                                               @RequestParam(required = false) Integer version) {
        return Result.success("已设置值日", workbenchClassService.setDuty(
                currentTeacherId(), id, dto.getDay(), dto.getStudents(), version));
    }

    /** 清空某一天的值日。 */
    @DeleteMapping("/{id}/duty")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<Map<String, Object>> clearDuty(@PathVariable String id,
                                                 @RequestParam Integer day,
                                                 @RequestParam(required = false) Integer version) {
        return Result.success("已清空值日", workbenchClassService.clearDuty(
                currentTeacherId(), id, day, version));
    }

    /** 安排座位：body {@code {student, seat}}；座位键见 DTO 注释。 */
    @PutMapping("/{id}/seats")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<Map<String, Object>> setSeat(@PathVariable String id,
                                               @Valid @RequestBody WorkbenchSeatSetDTO dto,
                                               @RequestParam(required = false) Integer version) {
        return Result.success("已安排座位", workbenchClassService.setSeat(
                currentTeacherId(), id, dto.getStudent(), dto.getSeat(), version));
    }

    /** 清空某位学生的座位。 */
    @DeleteMapping("/{id}/seats")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<Map<String, Object>> clearSeat(@PathVariable String id,
                                                 @RequestParam String student,
                                                 @RequestParam(required = false) Integer version) {
        return Result.success("已清空座位", workbenchClassService.clearSeat(
                currentTeacherId(), id, student, version));
    }

    /** 自动排座：body {@code {rows, cols, startRow?, startCol?, keepExisting?}}，按名单顺序行优先填满。 */
    @PostMapping("/{id}/seats/auto")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<Map<String, Object>> autoSeat(@PathVariable String id,
                                                @Valid @RequestBody WorkbenchSeatAutoDTO dto,
                                                @RequestParam(required = false) Integer version) {
        return Result.success("已自动排座", workbenchClassService.autoSeat(
                currentTeacherId(), id, dto.getRows(), dto.getCols(),
                dto.getStartRow() == null ? 0 : dto.getStartRow(),
                dto.getStartCol() == null ? 0 : dto.getStartCol(),
                Boolean.TRUE.equals(dto.getKeepExisting()), version));
    }

    /** 登记成绩：body {@code {exam, student, part?, score}}。 */
    @PutMapping("/{id}/scores")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<Map<String, Object>> setScore(@PathVariable String id,
                                                @Valid @RequestBody WorkbenchScoreSetDTO dto,
                                                @RequestParam(required = false) Integer version) {
        return Result.success("已登记成绩", workbenchClassService.setScore(
                currentTeacherId(), id, dto.getExam(), dto.getStudent(),
                dto.getPart(), dto.getScore(), version));
    }

    /** 清空某位学生某场考试（某个分项）的成绩。 */
    @DeleteMapping("/{id}/scores")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<Map<String, Object>> clearScore(@PathVariable String id,
                                                  @RequestParam String exam,
                                                  @RequestParam String student,
                                                  @RequestParam(required = false) String part,
                                                  @RequestParam(required = false) Integer version) {
        return Result.success("已清空成绩", workbenchClassService.clearScore(
                currentTeacherId(), id, exam, student, part, version));
    }

    /** 兼容三种请求体：单对象 / 数组 / {students:[...]}。 */
    private List<WorkbenchStudentAddDTO> parseStudents(JsonNode body) {
        if (body == null || body.isNull()) {
            throw new BusinessException(400, "请提供学生信息");
        }
        List<WorkbenchStudentAddDTO> inputs = new ArrayList<>();
        if (body.isArray()) {
            for (JsonNode node : body) {
                inputs.add(objectMapper.convertValue(node, WorkbenchStudentAddDTO.class));
            }
        } else if (body.isObject() && body.has("students") && body.get("students").isArray()) {
            for (JsonNode node : body.get("students")) {
                inputs.add(objectMapper.convertValue(node, WorkbenchStudentAddDTO.class));
            }
        } else if (body.isObject()) {
            inputs.add(objectMapper.convertValue(body, WorkbenchStudentAddDTO.class));
        } else {
            throw new BusinessException(400, "学生信息必须是对象或数组");
        }
        return inputs;
    }

    private Long currentTeacherId() {
        Long userId = SecurityUtils.getCurrentUserId();
        if (userId == null) {
            throw new BusinessException(401, "登录状态已失效，请重新登录");
        }
        return userId;
    }
}
