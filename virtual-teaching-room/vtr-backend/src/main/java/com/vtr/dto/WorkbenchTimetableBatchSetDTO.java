package com.vtr.dto;

import lombok.Data;

import javax.validation.Valid;
import javax.validation.constraints.Max;
import javax.validation.constraints.Min;
import javax.validation.constraints.NotBlank;
import javax.validation.constraints.NotEmpty;
import javax.validation.constraints.NotNull;
import javax.validation.constraints.Size;
import java.util.List;

/**
 * 工作台整表调课：批量写入一个班一周的课表。
 *
 * <p>对应 state_json 的 {@code tt["<day>|<periodId>"] = {cid, kind, room, note}}。
 * 一次请求覆盖所有 cells；某格原排的是别的班时直接覆盖，和前端「我的课表」批量编辑一致。</p>
 */
@Data
public class WorkbenchTimetableBatchSetDTO {

    @NotEmpty(message = "cells 不能为空")
    @Valid
    private List<Cell> cells;

    @Data
    public static class Cell {
        @NotNull(message = "缺少星期几")
        @Min(value = 1, message = "星期几取 1-7（周一到周日）")
        @Max(value = 7, message = "星期几取 1-7（周一到周日）")
        private Integer day;

        @NotBlank(message = "缺少节次")
        @Size(max = 30, message = "节次过长")
        private String period;

        @Size(max = 20, message = "课程类型过长")
        private String kind;

        @Size(max = 60, message = "教室名称过长")
        private String room;

        @Size(max = 200, message = "备注过长")
        private String note;
    }
}
