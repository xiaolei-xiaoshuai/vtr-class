package com.vtr.service;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.vtr.common.exception.BusinessException;
import com.vtr.common.exception.NotFoundException;
import com.vtr.dto.AiChatRequest;
import com.vtr.dto.AiDraftRequest;
import com.vtr.entity.AiAgentArtifact;
import com.vtr.repository.AiAgentArtifactRepository;
import com.vtr.security.SecurityUtils;
import com.vtr.vo.AiAgentArtifactVO;
import com.vtr.vo.AiChatVO;
import com.vtr.vo.AiSourceVO;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.util.StringUtils;

import java.time.LocalDateTime;
import java.util.List;

/** 课程级 Agent 编排器：检索本地知识库，生成可审核的教学产物。 */
@Service
@RequiredArgsConstructor
public class AiTeachingAgentService {
    private final AiDocumentService aiDocumentService;
    private final KimiAiService kimiAiService;
    private final AiAgentOutputValidator outputValidator;
    private final AiAgentArtifactRepository artifactRepository;
    private final ObjectMapper objectMapper;

    @Transactional
    public AiAgentArtifactVO execute(AiChatRequest request) {
        long startedAt = System.nanoTime();
        if (request == null) throw new BusinessException(400, "请求不能为空");
        if (!StringUtils.hasText(request.getMessage())) throw new BusinessException(400, "Agent任务不能为空");
        String task = normalizeTask(request.getAgentTask());
        // 有课程时：教案、题目和学情分析属于课程教研产物，必须由课程教师团队发起。
        // 没有课程时（班主任模板：班会 / 家长会 / 谈心等），只要求登录，检索环节跳过。
        if (request.getCourseId() != null) {
            aiDocumentService.requireCourseEditor(request.getCourseId());
        }

        request.setAgentTask(task);
        request.setRetrievedDocumentContext(null);
        AiDocumentService.RetrievedDocumentContext context = request.getCourseId() == null
                ? new AiDocumentService.RetrievedDocumentContext(
                        "课程知识库", "[系统提示：本次任务没有关联课程，未做课程资料检索。]", 0, List.of(), "NONE")
                : aiDocumentService.retrieveForCourse(
                        request.getCourseId(), request.getChapter(), request.getMessage(), true);
        request.setDocumentName(context.documentName());
        request.setRetrievedDocumentContext(context.content());
        AiChatVO answer = kimiAiService.chat(request);
        // Agent 入口不经过 AiAssistantController，必须在这里把检索依据显式挂到产物上。
        answer.setSources(context.sources());
        answer.setHasEvidence(context.chunkCount() > 0);
        answer.setRetrievalMode(context.retrievalMode());
        answer.setRetrievedChunkCount(context.chunkCount());
        answer.setLatencyMs(Math.max(0L, (System.nanoTime() - startedAt) / 1_000_000L));

        AiAgentArtifact artifact = new AiAgentArtifact();
        artifact.setCourseId(request.getCourseId());
        artifact.setCreatedBy(SecurityUtils.getCurrentUserId());
        artifact.setTaskType(task);
        artifact.setTitle(titleOf(task, request));
        artifact.setContent(answer.getReply());
        artifact.setSourcesJson(writeSources(answer.getSources()));
        LocalDateTime now = LocalDateTime.now();
        // 教学大纲无需管理员审核，AI 生成后直接通过；其余产物保持审核流程。
        boolean templateArtifact = StringUtils.hasText(request.getContextTitle());
        String status = switch (task) {
            case "TUTOR" -> templateArtifact ? "PENDING_REVIEW" : "USED";
            case "TEACHING_OUTLINE" -> "APPROVED";
            default -> "PENDING_REVIEW";
        };
        artifact.setStatus(status);
        artifact.setReviewRemark(outputValidator.warning(task, answer.getReply(),
                Boolean.TRUE.equals(answer.getHasEvidence())));
        if ("APPROVED".equals(status)) {
            artifact.setReviewedBy(SecurityUtils.getCurrentUserId());
            artifact.setReviewedAt(now);
        }
        artifact.setCreatedAt(now);
        artifact.setUpdatedAt(now);
        return toVO(artifactRepository.save(artifact), answer.getSources(), answer);
    }

    /**
     * 保存一份“模板草稿”：不调用模型，内容由调用方给出（模板骨架 + 提示词）。
     * 状态固定 PENDING_REVIEW，由教师审核后再用；不会冒充 AI 生成。
     */
    @Transactional
    public AiAgentArtifactVO createDraft(AiDraftRequest request) {
        if (request == null) throw new BusinessException(400, "草稿内容不能为空");
        if (request.getCourseId() != null) {
            aiDocumentService.requireCourseEditor(request.getCourseId());
        }
        String title = request.getTitle() == null ? "" : request.getTitle().trim();
        String content = request.getContent() == null ? "" : request.getContent().trim();
        if (title.isEmpty()) throw new BusinessException(400, "标题不能为空");
        if (content.isEmpty()) throw new BusinessException(400, "内容不能为空");
        AiAgentArtifact artifact = new AiAgentArtifact();
        artifact.setCourseId(request.getCourseId());
        artifact.setSourceModule("WORKBENCH");
        artifact.setSpecId(StringUtils.hasText(request.getSpecId()) ? request.getSpecId().trim() : null);
        artifact.setScopeJson(StringUtils.hasText(request.getScopeJson()) ? request.getScopeJson().trim() : null);
        artifact.setCreatedBy(SecurityUtils.getCurrentUserId());
        artifact.setTaskType(StringUtils.hasText(request.getTaskType())
                ? request.getTaskType().trim().toUpperCase() : "WORKBENCH_TEMPLATE");
        artifact.setTitle(title.length() > 255 ? title.substring(0, 255) : title);
        artifact.setContent(content);
        artifact.setStatus("PENDING_REVIEW");
        artifact.setReviewRemark("模板草稿：未调用模型");
        LocalDateTime now = LocalDateTime.now();
        artifact.setCreatedAt(now);
        artifact.setUpdatedAt(now);
        return toVO(artifactRepository.save(artifact), List.of());
    }

    @Transactional(readOnly = true)
    public List<AiAgentArtifactVO> list(Long courseId) {
        if (courseId == null) {
            Long me = SecurityUtils.getCurrentUserId();
            return artifactRepository.findByCreatedByOrderByCreatedAtDesc(me).stream()
                    .map(item -> toVO(item, readSources(item.getSourcesJson())))
                    .toList();
        }
        aiDocumentService.requireCourseAccess(courseId);
        boolean editor = aiDocumentService.isCourseEditor(courseId);
        return artifactRepository.findByCourseIdOrderByCreatedAtDesc(courseId).stream()
                // 未审核的教案、题目和学情分析属于教师工作草稿，学生只能看到教师审核通过的产物。
                .filter(item -> editor || "APPROVED".equals(item.getStatus()))
                .map(item -> toVO(item, readSources(item.getSourcesJson())))
                .toList();
    }

    /** 单份产物详情：创建人可看，管理员可看（用于把 AI 产物归档到课程）。 */
    public AiAgentArtifactVO detail(Long id) {
        AiAgentArtifact item = artifactRepository.findById(id)
                .orElseThrow(() -> new NotFoundException("AI 产物", id));
        if (!SecurityUtils.isAdmin() && !SecurityUtils.getCurrentUserId().equals(item.getCreatedBy())) {
            throw new BusinessException(403, "只能查看自己创建的 AI 产物");
        }
        return toVO(item, readSources(item.getSourcesJson()));
    }

    /**
     * 编辑草稿：只有创建人、且仍是 PENDING_REVIEW 的产物可以改标题和正文。
     * 审核通过后不允许再改，避免绕过审核。
     */
    @Transactional
    public AiAgentArtifactVO update(Long id, AiDraftRequest request) {
        AiAgentArtifact artifact = artifactRepository.findById(id)
                .orElseThrow(() -> new BusinessException(404, "AI产物不存在"));
        requireArtifactOwnerOrCourseEditor(artifact);
        if (!"PENDING_REVIEW".equals(artifact.getStatus())) {
            throw new BusinessException(409, "只有待审核的草稿可以编辑");
        }
        if (request == null) throw new BusinessException(400, "草稿内容不能为空");
        String content = request.getContent() == null ? "" : request.getContent().trim();
        if (content.isEmpty()) throw new BusinessException(400, "内容不能为空");
        if (StringUtils.hasText(request.getTitle())) {
            String title = request.getTitle().trim();
            artifact.setTitle(title.length() > 255 ? title.substring(0, 255) : title);
        }
        artifact.setContent(content);
        artifact.setReviewRemark("模板草稿：教师已补全，待审核");
        artifact.setUpdatedAt(LocalDateTime.now());
        return toVO(artifactRepository.save(artifact), readSources(artifact.getSourcesJson()));
    }

    /** 产物权限：课程产物看课程教师团队；无课程产物（班主任模板）看创建人本人。 */
    private void requireArtifactOwnerOrCourseEditor(AiAgentArtifact artifact) {
        if (artifact.getCourseId() != null) {
            aiDocumentService.requireCourseEditor(artifact.getCourseId());
            return;
        }
        Long me = SecurityUtils.getCurrentUserId();
        if (me == null || !me.equals(artifact.getCreatedBy())) {
            throw new BusinessException(403, "只能操作自己创建的产物");
        }
    }

    @Transactional
    public AiAgentArtifactVO review(Long id, String action, String remark) {
        AiAgentArtifact artifact = artifactRepository.findById(id)
                .orElseThrow(() -> new BusinessException(404, "AI产物不存在"));
        requireArtifactOwnerOrCourseEditor(artifact);
        if (!"PENDING_REVIEW".equals(artifact.getStatus())) {
            throw new BusinessException(409, "该 AI 产物已经审核过，不能重复审核");
        }
        if (!"APPROVE".equalsIgnoreCase(action) && !"REJECT".equalsIgnoreCase(action)) {
            throw new BusinessException(400, "审核操作无效");
        }
        artifact.setStatus("APPROVE".equalsIgnoreCase(action) ? "APPROVED" : "REJECTED");
        artifact.setReviewRemark(remark == null ? null : remark.trim());
        artifact.setReviewedBy(SecurityUtils.getCurrentUserId());
        artifact.setReviewedAt(LocalDateTime.now());
        artifact.setUpdatedAt(LocalDateTime.now());
        return toVO(artifactRepository.save(artifact), readSources(artifact.getSourcesJson()));
    }

    private String normalizeTask(String task) {
        if (!StringUtils.hasText(task)) return "TUTOR";
        String normalized = task.trim().toUpperCase();
        return switch (normalized) {
            case "TUTOR", "LESSON_PLAN", "QUESTION_GENERATION", "LEARNING_ANALYSIS", "KNOWLEDGE_MAP", "TEACHING_OUTLINE" -> normalized;
            default -> throw new BusinessException(400, "不支持的 Agent 任务类型");
        };
    }

    private String titleOf(String task, AiChatRequest request) {
        if (StringUtils.hasText(request.getContextTitle())) {
            // 工作台模板带 contextTitle（教案 / 说课稿 / 班会方案…），用它做产物标题
            String title = request.getContextTitle().trim();
            return title.length() > 60 ? title.substring(0, 60) : title;
        }
        String prefix = switch (task) {
            case "LESSON_PLAN" -> "AI备课方案";
            case "QUESTION_GENERATION" -> "AI题目草稿";
            case "LEARNING_ANALYSIS" -> "AI学情分析";
            case "KNOWLEDGE_MAP" -> "AI知识图谱";
            case "TEACHING_OUTLINE" -> "AI教学大纲草稿";
            default -> "AI学习辅导";
        };
        return prefix + (StringUtils.hasText(request.getChapter()) ? " · " + request.getChapter() : "");
    }

    private String writeSources(List<AiSourceVO> sources) {
        try { return objectMapper.writeValueAsString(sources == null ? List.of() : sources); }
        catch (Exception ignored) { return "[]"; }
    }

    private List<AiSourceVO> readSources(String value) {
        try {
            return objectMapper.readValue(value == null ? "[]" : value, new TypeReference<List<AiSourceVO>>() {});
        } catch (Exception ignored) { return List.of(); }
    }

    private AiAgentArtifactVO toVO(AiAgentArtifact item, List<AiSourceVO> sources) {
        AiAgentArtifactVO vo = toVO(item, sources, null);
        vo.setRoute("RAG");
        vo.setAnswerMode("TEACHING_AGENT");
        vo.setHasEvidence(sources != null && !sources.isEmpty());
        vo.setConfidence(vo.getHasEvidence() ? "HIGH" : "LOW");
        return vo;
    }

    private AiAgentArtifactVO toVO(AiAgentArtifact item, List<AiSourceVO> sources, AiChatVO answer) {
        AiAgentArtifactVO vo = new AiAgentArtifactVO();
        vo.setId(item.getId()); vo.setCourseId(item.getCourseId()); vo.setCreatedBy(item.getCreatedBy());
        vo.setTaskType(item.getTaskType()); vo.setTitle(item.getTitle()); vo.setContent(item.getContent());
        vo.setStatus(item.getStatus()); vo.setReviewRemark(item.getReviewRemark()); vo.setCreatedAt(item.getCreatedAt());
        vo.setSources(sources == null ? List.of() : sources);
        if (answer != null) {
            vo.setRequestId(answer.getRequestId());
            vo.setRoute(answer.getRoute());
            vo.setAnswerMode(answer.getAnswerMode());
            vo.setConfidence(answer.getConfidence());
            vo.setHasEvidence(answer.getHasEvidence());
            vo.setLatencyMs(answer.getLatencyMs());
            vo.setRetrievalMode(answer.getRetrievalMode());
            vo.setRetrievedChunkCount(answer.getRetrievedChunkCount());
            vo.setQualityStatus(answer.getQualityStatus());
        }
        return vo;
    }
}
