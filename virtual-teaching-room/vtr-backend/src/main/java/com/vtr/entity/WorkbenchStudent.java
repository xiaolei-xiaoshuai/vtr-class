package com.vtr.entity;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;
import org.springframework.data.annotation.CreatedDate;
import org.springframework.data.annotation.LastModifiedDate;
import org.springframework.data.jpa.domain.support.AuditingEntityListener;

import javax.persistence.*;
import java.time.LocalDateTime;

/**
 * 教师工作台里的「学生」镜像表，隶属 {@link WorkbenchClass}。
 *
 * <p>真相源仍然是 state_json 的 {@code state.classes[].students[]}；这里只做结构化读写。
 * {@code stateId} 保存前端 JSON 里的学生 id（例如 {@code stuc3s100}）。</p>
 */
@Data
@Entity
@Builder
@NoArgsConstructor
@AllArgsConstructor
@Table(name = "workbench_student",
        indexes = @Index(name = "idx_wb_student_class", columnList = "class_id"))
@EntityListeners(AuditingEntityListener.class)
public class WorkbenchStudent {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(name = "class_id", nullable = false)
    private Long classId;

    @Column(name = "teacher_id", nullable = false)
    private Long teacherId;

    /** 前端 JSON 里 students[].id。 */
    @Column(name = "state_id", length = 64)
    private String stateId;

    @Column(nullable = false, length = 60)
    private String name;

    /** 前端字段是 students[].no；这里叫 studentNo 更清楚。 */
    @Column(name = "student_no", length = 40)
    private String studentNo;

    /** M / F，和前端一致（UI 只判断 gender === 'F'）。 */
    @Column(length = 4)
    private String gender;

    @Column(name = "sort_order", nullable = false)
    private Integer sortOrder = 0;

    @CreatedDate
    @Column(name = "created_at", updatable = false)
    private LocalDateTime createdAt;

    @LastModifiedDate
    @Column(name = "updated_at")
    private LocalDateTime updatedAt;
}
