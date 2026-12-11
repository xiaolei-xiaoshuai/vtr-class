package com.vtr.dto;

import lombok.Data;

import javax.validation.constraints.Max;
import javax.validation.constraints.Min;
import javax.validation.constraints.NotNull;

/**
 * 工作台自动排座：按班级名单顺序，把还没有座位的学生依次填进「行 × 列」的座位网格。
 *
 * <p>座位键沿用前端格式：{@code 行-列}（从 0 开始，如 {@code 2-1}）。
 * 默认从第 0 行第 0 列开始、先清空再排；{@code keepExisting=true} 时保留已有座位，
 * 只给没座位的学生补位。座位不够时整批失败，不会排一半。</p>
 */
@Data
public class WorkbenchSeatAutoDTO {

    @NotNull(message = "缺少排数")
    @Min(value = 1, message = "排数至少为 1")
    @Max(value = 12, message = "排数最多为 12")
    private Integer rows;

    @NotNull(message = "缺少列数")
    @Min(value = 1, message = "列数至少为 1")
    @Max(value = 30, message = "列数最多为 30")
    private Integer cols;

    @Min(value = 0, message = "起始排不能小于 0")
    @Max(value = 11, message = "起始排最大为 11")
    private Integer startRow;

    @Min(value = 0, message = "起始列不能小于 0")
    @Max(value = 29, message = "起始列最大为 29")
    private Integer startCol;

    private Boolean keepExisting;
}
