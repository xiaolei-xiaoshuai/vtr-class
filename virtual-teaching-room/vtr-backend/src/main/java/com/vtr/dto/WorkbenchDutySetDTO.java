package com.vtr.dto;

import lombok.Data;

import javax.validation.constraints.Max;
import javax.validation.constraints.Min;
import javax.validation.constraints.NotNull;
import java.util.List;

/**
 * 工作台值日：设置某个班某一天的值日学生，整组替换。
 *
 * <p>对应 state_json 的 {@code duty[classId]["<day>"] = [studentStateId...]}。
 * {@code students} 里可以放学生 id、学号或姓名；后端在本班范围内解析。</p>
 */
@Data
public class WorkbenchDutySetDTO {

    @NotNull(message = "缺少星期几")
    @Min(value = 1, message = "星期几取 1-7（周一到周日）")
    @Max(value = 7, message = "星期几取 1-7（周一到周日）")
    private Integer day;

    /** 值日学生，整组替换；空数组表示清空这一天。 */
    @NotNull(message = "缺少值日学生")
    private List<String> students;
}
