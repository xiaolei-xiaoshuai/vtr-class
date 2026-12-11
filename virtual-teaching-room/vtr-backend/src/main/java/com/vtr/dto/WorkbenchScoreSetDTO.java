package com.vtr.dto;

import lombok.Data;

import javax.validation.constraints.NotBlank;
import javax.validation.constraints.NotNull;
import javax.validation.constraints.Size;

/**
 * 工作台成绩：登记 / 修改某场考试里一位学生的分数。
 *
 * <p>对应 state_json 的 {@code exams[].scores[studentStateId][partName] = 分数}。
 * {@code exam} 可传考试 id 或标题，后端在该班关联的考试里解析；{@code part} 是分项名称，
 * 单分项考试可以不填。{@code student} 可传学生 id、学号或姓名。</p>
 */
@Data
public class WorkbenchScoreSetDTO {

    @NotBlank(message = "缺少考试")
    @Size(max = 80, message = "考试标识过长")
    private String exam;

    @NotBlank(message = "缺少学生")
    @Size(max = 64, message = "学生标识过长")
    private String student;

    @Size(max = 40, message = "分项名称过长")
    private String part;

    @NotNull(message = "缺少分数")
    private Double score;
}
