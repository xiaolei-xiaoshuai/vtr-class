package com.vtr.dto;

import lombok.Data;

import javax.validation.constraints.NotBlank;
import javax.validation.constraints.Size;

/**
 * 工作台座位：把某个班里的一位学生安排到指定座位。
 *
 * <p>对应 state_json 的 {@code classes[].seats[studentStateId] = "座位键"}。
 * 座位键沿用前端的格式：普通课桌是 {@code 行-列}（从 0 开始，如 {@code 2-1}），
 * 讲台两侧是 {@code L0 / R0}。{@code student} 可传学生 id、学号或姓名。</p>
 */
@Data
public class WorkbenchSeatSetDTO {

    @NotBlank(message = "缺少学生")
    @Size(max = 64, message = "学生标识过长")
    private String student;

    @NotBlank(message = "缺少座位")
    @Size(max = 12, message = "座位键过长")
    private String seat;
}
