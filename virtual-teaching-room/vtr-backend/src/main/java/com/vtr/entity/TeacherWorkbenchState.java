package com.vtr.entity;

import lombok.Getter;
import lombok.NoArgsConstructor;
import lombok.Setter;

import javax.persistence.*;
import java.time.LocalDateTime;

/**
 * 教师工作台（workstation-teacher）的服务端状态。
 *
 * <p>工作台有 15 个业务域、单教师单写者，因此整份状态存成一个 JSON 大字段，
 * 用 {@code version} 做乐观锁即可；不拆成几十张表。localStorage 降级为缓存。</p>
 */
@Getter
@Setter
@NoArgsConstructor
@Entity
@Table(name = "teacher_workbench_state",
        uniqueConstraints = @UniqueConstraint(name = "uk_wb_teacher", columnNames = "teacher_id"))
public class TeacherWorkbenchState {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(name = "teacher_id", nullable = false)
    private Long teacherId;

    /** 乐观锁版本号，每次保存 +1。 */
    @Column(nullable = false)
    private Integer version = 0;

    /** 工作台整份状态（前端 JSON.stringify 后的结果）。 */
    @Lob
    @Column(name = "state_json", nullable = false, columnDefinition = "LONGTEXT")
    private String stateJson;

    /** 前端数据结构版本，用于将来迁移。 */
    @Column(name = "schema_ver", nullable = false)
    private Integer schemaVer = 2;

    /** 首次入库时来自哪里：localStorage / v1.1 / rk / demo 等，便于排查。 */
    @Column(name = "migrated_from", length = 32)
    private String migratedFrom;

    @Column(name = "created_at", nullable = false)
    private LocalDateTime createdAt = LocalDateTime.now();

    @Column(name = "updated_at", nullable = false)
    private LocalDateTime updatedAt = LocalDateTime.now();
}
