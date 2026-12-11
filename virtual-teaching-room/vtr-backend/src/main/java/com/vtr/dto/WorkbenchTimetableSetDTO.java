package com.vtr.dto;

import lombok.Data;

import javax.validation.constraints.Max;
import javax.validation.constraints.Min;
import javax.validation.constraints.NotBlank;
import javax.validation.constraints.NotNull;
import javax.validation.constraints.Size;

/**
 * 工作台排课：把某个班排进周课表的某一格。
 *
 * <p>对应 state_json 的 {@code tt["<day>|<periodId>"] = {cid, kind, room, note}}。
 * {@code period} 支持节次 id（p1）、第几节（1 / 第1节 / 第一节）或节次名（早读）。</p>
 */
@Data
public class WorkbenchTimetableSetDTO {

    @NotNull(message = "缺少星期几")
    @Min(value = 1, message = "星期几取 1-7（周一到周日）")
    @Max(value = 7, message = "星期几取 1-7（周一到周日）")
    private Integer day;

    @NotBlank(message = "缺少节次")
    @Size(max = 30, message = "节次过长")
    private String period;

    /** 课程类型：正课 / 早读 / 辅导 / 晚自习 / 课后服务；不填默认正课。 */
    @Size(max = 20, message = "课程类型过长")
    private String kind;

    @Size(max = 60, message = "教室名称过长")
    private String room;

    @Size(max = 200, message = "备注过长")
    private String note;
}
