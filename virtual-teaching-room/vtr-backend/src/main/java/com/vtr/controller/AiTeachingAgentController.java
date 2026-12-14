package com.vtr.controller;

import com.vtr.common.Result;
import com.vtr.dto.AiChatRequest;
import com.vtr.dto.AiDraftRequest;
import com.vtr.service.AiTeachingAgentService;
import com.vtr.vo.AiAgentArtifactVO;
import lombok.RequiredArgsConstructor;
import org.springframework.validation.annotation.Validated;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.*;

import javax.validation.Valid;
import java.util.List;

@Validated
@RestController
@RequestMapping("/api/ai/teaching-agent")
@RequiredArgsConstructor
public class AiTeachingAgentController {
    private final AiTeachingAgentService agentService;

    @PostMapping
    @PreAuthorize("isAuthenticated()")
    public Result<AiAgentArtifactVO> execute(@RequestBody @Valid AiChatRequest request) {
        return Result.success(agentService.execute(request));
    }

    /** 模板草稿：模型未配置时先把模板骨架 + 提示词落成可审核产物。 */
    @PostMapping("/drafts")
    @PreAuthorize("isAuthenticated()")
    public Result<AiAgentArtifactVO> createDraft(@RequestBody @Valid AiDraftRequest request) {
        return Result.success(agentService.createDraft(request));
    }

    /**
     * 产物列表：带 courseId 看这门课；不带就看自己创建的全部产物
     * （班主任模板没有课程，只能按创建人查）。
     */
    @GetMapping("/artifacts")
    @PreAuthorize("isAuthenticated()")
    public Result<List<AiAgentArtifactVO>> list(@RequestParam(required = false) Long courseId) {
        return Result.success(agentService.list(courseId));
    }

    /** 单份产物详情：编辑草稿前 / 归档到课程时读取。 */
    @GetMapping("/artifacts/{id}")
    @PreAuthorize("isAuthenticated()")
    public Result<AiAgentArtifactVO> detail(@PathVariable Long id) {
        return Result.success(agentService.detail(id));
    }

    /** 编辑草稿：仅创建人 + 仅 PENDING_REVIEW（审核通过后不可改）。 */
    @PutMapping("/artifacts/{id}")    @PreAuthorize("isAuthenticated()")
    public Result<AiAgentArtifactVO> update(@PathVariable Long id,
                                            @RequestBody @Valid AiDraftRequest request) {
        return Result.success(agentService.update(id, request));
    }

    @PostMapping("/artifacts/{id}/review")
    @PreAuthorize("isAuthenticated()")
    public Result<AiAgentArtifactVO> review(@PathVariable Long id,
                                            @RequestParam String action,
                                            @RequestParam(required = false) String remark) {
        return Result.success(agentService.review(id, action, remark));
    }
}
