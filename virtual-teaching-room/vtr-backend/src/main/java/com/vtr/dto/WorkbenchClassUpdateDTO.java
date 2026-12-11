package com.vtr.dto;

import lombok.Data;

import javax.validation.constraints.Size;

/** 工作台改班：改名 / 改教室 / 设班主任班，字段都可选。 */
@Data
public class WorkbenchClassUpdateDTO {

    @Size(max = 60, message = "班级名称过长")
    private String name;

    @Size(max = 60, message = "教室名称过长")
    private String room;

    private Boolean headTeacher;
}
