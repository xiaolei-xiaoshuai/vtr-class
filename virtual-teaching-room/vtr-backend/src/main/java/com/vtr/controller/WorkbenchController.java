package com.vtr.controller;

import com.vtr.common.Result;
import com.vtr.common.exception.BusinessException;
import com.vtr.dto.WorkbenchStateDTO;
import com.vtr.dto.WorkbenchStateSaveDTO;
import com.vtr.security.SecurityUtils;
import com.vtr.service.WorkbenchStateService;
import lombok.RequiredArgsConstructor;
import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.*;

import javax.validation.Valid;

/**
 * 教师工作台状态接口。
 *
 * <p>工作台整份数据以 JSON 存在服务端，服务端为准，浏览器 localStorage 只作缓存。
 * 只允许教师/管理员访问，且只能读写自己的那一行。</p>
 */
@RestController
@RequestMapping("/api/workbench")
@RequiredArgsConstructor
public class WorkbenchController {

    private final WorkbenchStateService workbenchStateService;

    @GetMapping("/state")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<WorkbenchStateDTO> getState() {
        return Result.success(workbenchStateService.get(currentTeacherId()));
    }

    @PutMapping("/state")
    @PreAuthorize("hasAnyRole('TEACHER','ADMIN','ADMINISTRATOR','SUPER_ADMIN')")
    public Result<WorkbenchStateDTO> saveState(@Valid @RequestBody WorkbenchStateSaveDTO dto) {
        return Result.success("已保存", workbenchStateService.save(currentTeacherId(), dto));
    }

    private Long currentTeacherId() {
        Long userId = SecurityUtils.getCurrentUserId();
        if (userId == null) {
            throw new BusinessException(401, "登录状态已失效，请重新登录");
        }
        return userId;
    }
}
