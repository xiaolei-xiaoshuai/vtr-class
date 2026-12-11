package com.vtr.dto;

import lombok.Data;

import javax.validation.constraints.NotBlank;
import javax.validation.constraints.Size;

/**
 * 工作台模板草稿：模型未配置时，用模板骨架 + 提示词先落一份可审核的产物，
 * 明确标注“未调用模型”，不冒充 AI 生成内容。
 */
@Data
public class AiDraftRequest {

    /** 可选：课程域产物带课程 ID；非课程域（如调座位）为 null。 */
    private Long courseId;

    @Size(max = 64, message = "模板 ID 不能超过 64 个字符")
    private String specId;

    @Size(max = 40, message = "任务类型不能超过 40 个字符")
    private String taskType;

    @NotBlank(message = "标题不能为空")
    @Size(max = 255, message = "标题不能超过 255 个字符")
    private String title;

    @NotBlank(message = "内容不能为空")
    private String content;

    @Size(max = 1024, message = "范围信息不能超过 1024 个字符")
    private String scopeJson;
}
