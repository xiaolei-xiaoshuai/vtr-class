package com.vtr.controller;

import com.vtr.common.Result;
import com.vtr.entity.Course;
import com.vtr.entity.CourseChapter;
import com.vtr.entity.Courseware;
import com.vtr.entity.TeacherWorkbenchState;
import com.vtr.repository.CourseChapterRepository;
import com.vtr.repository.CourseRepository;
import com.vtr.repository.CoursewareRepository;
import com.vtr.repository.TeacherWorkbenchStateRepository;
import lombok.RequiredArgsConstructor;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

import java.util.LinkedHashMap;
import java.util.Map;

/** 本地演示用：暴露只读统计端点，供 agent-demo.html 拉取真实数据。 */
@RestController
@RequestMapping("/api/public/agent-stats")
@RequiredArgsConstructor
public class AgentStatsController {

    private final CourseRepository courseRepository;
    private final CourseChapterRepository courseChapterRepository;
    private final CoursewareRepository coursewareRepository;
    private final TeacherWorkbenchStateRepository teacherWorkbenchStateRepository;

    @GetMapping
    public Result<Map<String, Object>> stats() {
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("course", courseRepository.count());
        data.put("course_chapter", courseChapterRepository.count());
        data.put("courseware", coursewareRepository.count());
        data.put("teacher_workbench_state", teacherWorkbenchStateRepository.count());
        // 最近 10 条课程
        data.put("recent_courses", courseRepository.findAll().stream()
                .sorted((a, b) -> {
                    Long ia = a.getId(), ib = b.getId();
                    return ib.compareTo(ia);
                })
                .limit(10)
                .map(c -> Map.of(
                        "id", c.getId(),
                        "name", c.getCourseName() == null ? "" : c.getCourseName(),
                        "createdBy", c.getCreatedBy() == null ? "" : c.getCreatedBy()
                ))
                .toList());
        return Result.success(data);
    }
}
