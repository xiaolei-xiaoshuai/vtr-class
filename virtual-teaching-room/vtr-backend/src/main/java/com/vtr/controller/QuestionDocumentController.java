package com.vtr.controller;

import com.vtr.common.Result;
import com.vtr.common.exception.BusinessException;
import com.vtr.entity.CourseSection;
import com.vtr.entity.LearningQuestion;
import com.vtr.repository.CourseRepository;
import com.vtr.repository.CourseMemberRepository;
import com.vtr.repository.CourseSectionRepository;
import com.vtr.repository.LearningQuestionRepository;
import com.vtr.security.CustomUserDetails;
import com.vtr.service.QuestionDocumentParser;
import lombok.RequiredArgsConstructor;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.multipart.MultipartFile;

import java.io.IOException;
import java.util.List;
import java.util.Map;
import java.util.Set;

@RestController
@RequestMapping("/api/learning-resources/questions")
@RequiredArgsConstructor
public class QuestionDocumentController {
    private final QuestionDocumentParser parser;
    private final CourseRepository courseRepository;
    private final CourseMemberRepository courseMemberRepository;
    private final CourseSectionRepository courseSectionRepository;
    private final LearningQuestionRepository learningQuestionRepository;

    @PostMapping("/parse-document")
    @PreAuthorize("hasRole('TEACHER')")
    public Result<List<Map<String, String>>> parseDocument(@RequestParam Long courseId,
                                                            @RequestParam Long sectionId,
                                                            @RequestParam("file") MultipartFile file) {
        CustomUserDetails user = (CustomUserDetails) SecurityContextHolder.getContext().getAuthentication().getPrincipal();
        boolean canManage = courseRepository.findById(courseId).map(course -> user.getId().equals(course.getCreatedBy())).orElse(false)
                || courseMemberRepository.findByCourseIdAndUserId(courseId, user.getId())
                .map(member -> "ACTIVE".equals(member.getStatus()) && Set.of("OWNER", "CO_TEACHER", "TEACHING_ASSISTANT").contains(member.getRole()))
                .orElse(false);
        if (!canManage) throw new BusinessException("只能建设自己负责课程的题库");
        if (sectionId == null) throw new BusinessException("请先选择课程小节");
        if (file == null || file.isEmpty()) throw new BusinessException("文件不能为空");
        if (file.getSize() > 20 * 1024 * 1024) throw new BusinessException("题库文档不能超过20MB");
        try {
            return Result.success(parser.parse(file));
        } catch (IllegalArgumentException e) {
            throw new BusinessException(e.getMessage());
        } catch (IOException e) {
            throw new BusinessException("题库文档读取失败，请检查文件内容");
        }
    }

    @PostMapping("/import-document")
    @PreAuthorize("hasRole('TEACHER')")
    public Result<Map<String, Object>> importDocument(@RequestParam Long courseId,
                                                      @RequestParam Long sectionId,
                                                      @RequestParam("file") MultipartFile file) {
        CustomUserDetails user = (CustomUserDetails) SecurityContextHolder.getContext().getAuthentication().getPrincipal();
        requireCourseManager(courseId, user.getId());
        if (sectionId == null) throw new BusinessException("请先选择课程小节");
        CourseSection section = courseSectionRepository.findByIdAndCourseId(sectionId, courseId)
                .orElseThrow(() -> new BusinessException("小节不属于当前课程"));
        if (file == null || file.isEmpty()) throw new BusinessException("文件不能为空");
        if (file.getSize() > 20 * 1024 * 1024) throw new BusinessException("题库文档不能超过20MB");

        List<Map<String, String>> parsed;
        try {
            parsed = parser.parse(file);
        } catch (IllegalArgumentException e) {
            throw new BusinessException(e.getMessage());
        } catch (IOException e) {
            throw new BusinessException("题库文档读取失败，请检查文件内容");
        }
        if (parsed.isEmpty()) throw new BusinessException("文档里没有识别出题目");

        List<Long> ids = new java.util.ArrayList<>();
        for (Map<String, String> item : parsed) {
            String stem = item.getOrDefault("stem", "").trim();
            String answer = item.getOrDefault("referenceAnswer", "").trim();
            if (stem.isBlank()) continue;
            String title = item.getOrDefault("title", "").trim();
            if (title.isBlank()) title = stem.length() > 60 ? stem.substring(0, 60) : stem;
            if (title.length() > 200) title = title.substring(0, 200);
            LearningQuestion question = LearningQuestion.builder()
                    .title(title)
                    .stem(stem)
                    .questionType(item.getOrDefault("questionType", "SINGLE_CHOICE"))
                    .options(item.getOrDefault("options", ""))
                    .referenceAnswer(answer)
                    .analysis(item.getOrDefault("analysis", ""))
                    .difficulty(parseDifficulty(item.get("difficulty")))
                    .knowledgePoint(item.getOrDefault("knowledgePoint", ""))
                    .courseId(courseId)
                    .chapter(section.getTitle())
                    .sectionId(sectionId)
                    .teacherId(user.getId())
                    .status("PUBLISHED")
                    .build();
            ids.add(learningQuestionRepository.save(question).getId());
        }
        return Result.success(Map.of(
                "imported", ids.size(),
                "questionIds", ids
        ));
    }

    private void requireCourseManager(Long courseId, Long userId) {
        boolean canManage = courseRepository.findById(courseId).map(course -> userId.equals(course.getCreatedBy())).orElse(false)
                || courseMemberRepository.findByCourseIdAndUserId(courseId, userId)
                .map(member -> "ACTIVE".equals(member.getStatus()) && Set.of("OWNER", "CO_TEACHER", "TEACHING_ASSISTANT").contains(member.getRole()))
                .orElse(false);
        if (!canManage) throw new BusinessException("只能建设自己负责课程的题库");
    }

    private int parseDifficulty(String raw) {
        try {
            int value = Integer.parseInt(String.valueOf(raw).trim());
            return Math.max(1, Math.min(5, value));
        } catch (NumberFormatException ignored) {
            return 3;
        }
    }
}
