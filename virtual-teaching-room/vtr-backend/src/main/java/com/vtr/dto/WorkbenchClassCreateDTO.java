package com.vtr.dto;

import lombok.Data;

import javax.validation.constraints.NotBlank;
import javax.validation.constraints.Size;

/** 工作台建班：{name, room?, headTeacher?}。 */
@Data
public class WorkbenchClassCreateDTO {

    @NotBlank(message = "班级名称不能为空")
    @Size(max = 60, message = "班级名称过长")
    private String name;

    @Size(max = 60, message = "教室名称过长")
    private String room;

    /** 是否设为班主任班（对应 state.settings.hr）。 */
    private Boolean headTeacher;
}
