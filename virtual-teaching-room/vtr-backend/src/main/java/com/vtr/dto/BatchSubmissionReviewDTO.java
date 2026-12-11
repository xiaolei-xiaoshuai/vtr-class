package com.vtr.dto;

import lombok.Data;

import javax.validation.constraints.NotEmpty;
import javax.validation.constraints.NotNull;
import java.util.List;

/** 作业提交批量给分：一次给多条提交打同一个分。 */
@Data
public class BatchSubmissionReviewDTO {

    @NotEmpty(message = "提交记录 ID 列表不能为空")
    private List<Long> submissionIds;

    @NotNull(message = "分数不能为空")
    private Integer score;

    private String comment;
}
